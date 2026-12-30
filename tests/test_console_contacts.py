"""
The console's side of the Contacts app: its page, its routes, its refusals.

A real server runs on an ephemeral loopback port and every HTTP call goes
through a worker thread (see ``test_console_fleet``). The app is built through an
:class:`AppHost` like the node does, so "the app is off" means what it means in
production: no page, no routes.
"""
import asyncio

import pytest

from src.app_registry import CONTACTS_APP_ID, AppHost, AppRegistry
from src.apps.contacts import ContactsApp
from src.apps.contacts_state import ContactsState
from src.apps.contacts_web import ContactsBridge
from src.node import MeshNode
from src.node_id import NodeID
from src.webconsole import WebConsole
from tests.conftest import make_manager
from tests.test_console_fleet import StubClient, _get, _post
from tests.test_webconsole import _login, PW

ME = NodeID(bytes([0x11]) * 20)
ADA = "aa" * 20
BOB = "bb" * 20


async def _make(enabled=True):
    node = MeshNode(transport_manager=make_manager())
    registry = AppRegistry(None)
    registry.set_enabled("contacts", enabled)
    host = AppHost(registry, app_storage=node.app_storage)

    async def build():
        app = ContactsApp(StubClient(), node_id=ME, state=ContactsState(me=ME.raw.hex()))
        return app, ContactsBridge(app)

    host.register("contacts", build)
    await host.apply()
    console = WebConsole(node, host="127.0.0.1", port=0, use_tls=False,
                         password=PW, app_host=host)
    console.start(loop=asyncio.get_running_loop())
    return node, console, host


@pytest.fixture
async def running():
    node, console, host = await _make()
    _, token = await _login(console)
    try:
        yield console, token
    finally:
        console.stop()
        await host.stop_all()
        await node.stop()


async def _book(console, token):
    status, _, _, body = await _get(console, "/api/contacts/state", token)
    assert status == 200
    return body["book"], body


class TestThePage:
    async def test_it_is_served_only_while_the_app_runs(self):
        node, console, host = await _make(enabled=False)
        try:
            for path in ("/contacts", "/contacts.js", "/contacts.css"):
                status, _, _, _ = await _get(console, path)
                assert status == 404, path
            _, token = await _login(console)
            status, _, _, _ = await _get(console, "/api/contacts/state", token)
            assert status == 404
        finally:
            console.stop(); await host.stop_all(); await node.stop()

    async def test_the_markup_is_public_and_the_api_is_not(self, running):
        console, token = running
        for path in ("/contacts", "/contacts.js", "/contacts.css"):
            status, _, body, _ = await _get(console, path)
            assert status == 200 and body, path
        for path in ("/api/contacts/state", "/api/contacts/people?q=ada",
                     "/api/contacts/export?book=" + "ab" * 16):
            status, _, _, _ = await _get(console, path)
            assert status == 401, path
        status, _, _, _ = await _post(console, "/api/contacts/save", None,
                                      {"book": "x", "name": "n"})
        assert status == 401

    async def test_the_page_loads_the_catalogue_after_the_theme(self):
        from src import webassets
        html = webassets.CONTACTS_HTML
        assert html.index('<script src="/theme.js">') < html.index('<script src="/i18n.js">')


class TestAddingAndReading:
    async def test_a_saved_contact_is_in_the_next_read(self, running):
        console, token = running
        book, _ = await _book(console, token)
        status, _, _, saved = await _post(console, "/api/contacts/save", token, {
            "book": book, "name": "Ada", "nodes": [{"id": ADA, "label": "phone"}], "note": "hi"})
        assert status == 200 and saved["ok"] is True
        _, state = await _book(console, token)
        assert [c["name"] for c in state["contacts"]] == ["Ada"]
        assert state["contacts"][0]["nodes"] == [{"id": ADA, "label": "phone"}]

    async def test_a_book_that_is_not_there_says_why_in_a_code(self, running):
        console, token = running
        status, _, _, body = await _post(console, "/api/contacts/save", token,
                                         {"book": "not-a-book", "name": "Ada"})
        assert status == 400 and body["why"] == "no_book" and body["ok"] is False

    async def test_a_contact_with_nothing_in_it_is_refused(self, running):
        console, token = running
        book, _ = await _book(console, token)
        status, _, _, body = await _post(console, "/api/contacts/save", token, {"book": book})
        assert status == 400 and body["why"] == "empty"

    async def test_an_id_that_is_not_a_node_is_left_out(self, running):
        console, token = running
        book, _ = await _book(console, token)
        status, _, _, _ = await _post(console, "/api/contacts/save", token, {
            "book": book, "name": "Ada",
            "nodes": [{"id": "zz" * 20}, {"id": ADA, "label": "phone"}]})
        # The entry is kept without the bad node rather than with a lie in it.
        assert status == 200
        _, state = await _book(console, token)
        [ada] = state["contacts"]
        assert ada["nodes"] == [{"id": ADA, "label": "phone"}]

    async def test_people_search_finds_a_saved_contact_first(self, running):
        console, token = running
        book, _ = await _book(console, token)
        await _post(console, "/api/contacts/save", token,
                    {"book": book, "name": "Ada Lovelace", "nodes": [{"id": ADA}]})
        status, _, _, found = await _get(console, "/api/contacts/people?q=lovel", token)
        assert status == 200
        assert found["results"][0]["kind"] == "contact"
        assert found["results"][0]["name"] == "Ada Lovelace"


class TestExportAndImport:
    async def test_a_book_leaves_as_a_vcard_and_comes_back(self, running):
        console, token = running
        book, _ = await _book(console, token)
        await _post(console, "/api/contacts/save", token,
                    {"book": book, "name": "Ada", "nodes": [{"id": ADA, "label": "main"}]})
        status, headers, body, _ = await _get(
            console, "/api/contacts/export?book=" + book, token)
        assert status == 200 and headers["content-type"].startswith("text/vcard")
        assert "attachment" in headers["content-disposition"]
        text = body.decode()
        assert "BEGIN:VCARD" in text and ADA in text
        other = await _post(console, "/api/contacts/book", token,
                            {"action": "create", "name": "Copy"})
        target = other[3]["book"]
        status, _, _, done = await _post(console, "/api/contacts/import", token,
                                         {"book": target, "text": text})
        assert status == 200 and done["added"] == 1

    async def test_the_same_file_twice_leaves_one_of_each_and_says_so(self, running):
        console, token = running
        book, _ = await _book(console, token)
        text = "\r\n".join(
            ["BEGIN:VCARD", "VERSION:3.0", "FN:Ada", "TEL;TYPE=CELL:000", "X-NMESH-NODE:" + ADA,
             "END:VCARD", "BEGIN:VCARD", "FN:Grace", "END:VCARD"])
        said = [(await _post(console, "/api/contacts/import", token,
                             {"book": book, "text": text}))[3] for _ in range(2)]
        assert [(d["added"], d["same"], d["skipped"]) for d in said] == [(2, 0, 0), (0, 2, 2)]
        assert said[0]["details_dropped"] == 1        # a phone number has no place here
        _, state = await _book(console, token)
        assert len(state["contacts"]) == 2

    async def test_an_exported_book_comes_back_as_itself(self, running):
        console, token = running
        book, _ = await _book(console, token)
        for name, node in (("Ada", ADA), ("Bob", BOB)):
            await _post(console, "/api/contacts/save", token,
                        {"book": book, "name": name, "nodes": [{"id": node}]})
        _, _, body, _ = await _get(console, "/api/contacts/export?book=" + book, token)
        _, state = await _book(console, token)
        await _post(console, "/api/contacts/delete", token,
                    {"book": book, "id": state["contacts"][0]["id"]})
        _, _, _, done = await _post(console, "/api/contacts/import", token,
                                    {"book": book, "text": body.decode()})
        assert (done["added"], done["same"]) == (1, 1)
        _, after = await _book(console, token)
        assert [c["id"] for c in after["contacts"]] == [c["id"] for c in state["contacts"]]

    async def test_a_file_with_no_contact_in_it_is_not_a_success(self, running):
        console, token = running
        book, _ = await _book(console, token)
        status, _, _, body = await _post(console, "/api/contacts/import", token,
                                         {"book": book, "text": "hello"})
        assert status == 400 and body["why"] == "no_cards"

    async def test_exporting_a_book_that_does_not_exist_is_a_404(self, running):
        console, token = running
        status, _, _, _ = await _get(console, "/api/contacts/export?book=nope", token)
        assert status == 404
        status, _, _, _ = await _get(console, "/api/contacts/export", token)
        assert status == 404

    async def test_an_import_larger_than_the_cap_is_refused(self, running):
        console, token = running
        book, _ = await _book(console, token)
        from tests.test_webconsole import _request
        big = b'{"book":"%s","text":"%s"}' % (book.encode(), b"A" * (2 * 1024 * 1024 + 4096))
        try:
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/contacts/import", token, None, big)
        except OSError:
            return              # the server stopped reading, which is the refusal
        assert status == 413


class TestMoving:
    def _bridge(self):
        app = ContactsApp(StubClient(), node_id=ME, state=ContactsState(me=ME.raw.hex()))
        return ContactsBridge(app), app.state

    def test_a_move_that_fails_leaves_the_contact_where_it_was_and_says_so(self, monkeypatch):
        """B34"""
        bridge, state = self._bridge()
        source, target = state.create_book("a"), state.create_book("b")
        _, ada = state.save(source, {"name": "Ada"})
        real = state.remove
        monkeypatch.setattr(state, "remove", lambda book, cid: (False, "full")
                            if book == source else real(book, cid))
        status, body = bridge.do_move({"book": source, "to": target, "id": ada["id"]})
        assert status == 400 and body["why"] == "full"
        assert len(state.entries(source)) == 1 and state.entries(target) == []


class TestNamesThatAreNotProof:
    async def test_an_offer_carries_the_known_name_and_the_id(self, running):
        console, token = running
        bridge = console._app_host.bridge("contacts")
        app = bridge._app
        app.names.update({ADA: "ada-laptop", BOB: "ÁDA lovelace"})
        book, _ = await _book(console, token)
        app.state.save(book, {"name": "Ada Lovelace", "nodes": [{"id": ADA}]})
        app.state.receive_offer(ADA, "1" * 32, "Family", "blue", "read", 1)
        app.state.receive_offer(BOB, "2" * 32, "Bank", "blue", "read", 1)
        _, state = await _book(console, token)
        mine, stranger = state["offers"]
        assert (mine["saved"], mine["pseudo"], mine["like"]) == ("Ada Lovelace", "ada-laptop", "")
        assert (stranger["saved"], stranger["like"]) == ("", "Ada Lovelace")

    async def test_a_stranger_wearing_a_contacts_name_is_marked_in_a_search(self, running):
        console, token = running
        bridge = console._app_host.bridge("contacts")
        book, _ = await _book(console, token)
        bridge.state.save(book, {"name": "Ada", "nodes": [{"id": ADA}]})

        async def lookup(query, wide=False):
            return [{"id": ADA, "pseudo": "Ada"}, {"id": BOB, "pseudo": "ada"},
                    {"id": "cc" * 20, "pseudo": "Adam"}]
        bridge._app.lookup = lookup
        _, _, _, found = await _get(console, "/api/contacts/people?q=ada", token)
        assert [r["like"] for r in found["results"] if r["kind"] == "node"] == ["", "Ada", ""]


class TestHostileCalls:
    async def test_an_unknown_operation_is_a_404(self, running):
        console, token = running
        for op in ("nope", "", "../state", "do_save", "__init__", "state"):
            status, _, _, _ = await _post(console, "/api/contacts/" + op, token, {})
            assert status == 404, op

    @pytest.mark.parametrize("body", [
        {}, {"book": 5}, {"book": ["a"]}, {"id": {"a": 1}}, {"name": "x" * 100000},
        {"nodes": "nope"}, {"nodes": [5, None, {"id": 3}]}, {"action": 7},
        {"query": {"a": 1}}, {"text": 5}, {"role": "root", "node": ADA},
    ])
    async def test_nonsense_never_becomes_a_server_error(self, running, body):
        console, token = running
        for op in ("save", "delete", "move", "book", "share", "unshare", "answer",
                   "people", "import"):
            status, _, _, doc = await _post(console, "/api/contacts/" + op, token, body)
            assert status < 500, (op, status)
            assert isinstance(doc, dict)

    async def test_a_body_that_is_not_json_is_not_a_server_error(self, running):
        console, token = running
        from tests.test_webconsole import _request
        status, _, _, _ = await asyncio.to_thread(
            _request, console, "POST", "/api/contacts/save", token, None, b"\xff\xfe not json")
        assert status < 500

    async def test_only_the_owner_can_share(self):
        """The right to write in somebody's book is not the right to hand it to
        a third node. The same call on a book of our own goes through."""
        node, console, host = await _make()
        try:
            _, token = await _login(console)
            state = host.app("contacts").state
            assert state.receive_offer(ADA, "ab" * 16, "Shared", "red", "write", 0)
            status, _, _, _ = await _post(console, "/api/contacts/answer", token,
                                          {"book": "ab" * 16, "from": ADA, "accept": True})
            assert status == 200 and state.book("ab" * 16)["role"] == "write"
            share = {"book": "ab" * 16, "node": BOB, "role": "read"}
            status, _, _, body = await _post(console, "/api/contacts/share", token, share)
            assert status == 400 and body["why"] == "not_owner"
            assert state.member_state("ab" * 16, BOB) is None
            status, _, _, _ = await _post(console, "/api/contacts/unshare", token, share)
            assert status == 400

            own, _ = await _book(console, token)
            share["book"] = own
            status, _, _, _ = await _post(console, "/api/contacts/share", token, share)
            assert status == 200 and state.member_state(own, BOB)["role"] == "read"
            status, _, _, _ = await _post(console, "/api/contacts/unshare", token, share)
            assert status == 200 and state.member_state(own, BOB) is None
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    def test_the_store_itself_refuses_a_mirror(self):
        """The route is not the only caller: the rule is held where the members
        are kept, with nothing in front of it."""
        state = ContactsState(me=ME.raw.hex())
        assert state.receive_offer(ADA, "ab" * 16, "Shared", "red", "write", 0)
        assert state.accept_offer(state.take_offer("ab" * 16, ADA))
        own = state.create_book("Mine", "blue")
        assert state.share(own, BOB, "read") is True
        assert state.share("ab" * 16, BOB, "read") is False
        assert state.member_state("ab" * 16, BOB) is None
        # A mirror carries no members, so one is written in by hand: the refusal
        # must rest on whose book it is, not on the list being empty.
        state._books["ab" * 16]["members"][BOB] = dict(state.member_state(own, BOB))
        assert state.unshare("ab" * 16, BOB) is False
        assert state.member_state("ab" * 16, BOB) is not None
        assert state.unshare(own, BOB) is True

    async def test_a_book_is_shared_with_somebody_else_and_somebody_real(self, running):
        console, token = running
        book, _ = await _book(console, token)
        # sharing with this very node is refused rather than looped
        status, _, _, body = await _post(console, "/api/contacts/share", token,
                                         {"book": book, "node": ME.raw.hex(), "role": "read"})
        assert status == 400 and body["why"] == "self"
        status, _, _, body = await _post(console, "/api/contacts/share", token,
                                         {"book": book, "node": "nothex", "role": "read"})
        assert status == 400 and body["why"] == "bad_node"


class TestChatPermissionRefusal:
    async def test_a_denied_write_is_a_403_with_the_permission_named(self):
        """Chat asking to save somebody without the permission is not a failure
        of the request: the page turns the answer into the question a person
        answers."""
        from src.apps.chat import ChatApp
        from src.apps.chat_web import ChatBridge
        node = MeshNode(transport_manager=make_manager())

        class Link:
            def access(self):
                return "denied"

            def call(self, op, **kw):
                from src.apps import contacts_link
                raise contacts_link.Denied("contacts.write")

        bridge = ChatBridge(ChatApp(StubClient()), peer=NodeID(bytes(range(20))),
                            contacts=Link())
        console = WebConsole(node, host="127.0.0.1", port=0, use_tls=False,
                             password=PW, chat_bridge=bridge)
        console.start(loop=asyncio.get_running_loop())
        try:
            _, token = await _login(console)
            status, _, _, body = await _post(console, "/api/chat/contact", token,
                                             {"op": "add", "id": ADA})
            assert status == 403
            assert body == {"ok": False, "error": "permission", "permission": "contacts.write"}
        finally:
            console.stop(); await node.stop()
