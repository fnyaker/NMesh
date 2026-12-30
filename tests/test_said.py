"""What the node says in English is also named, and every name has its words.

A page translates by identifier (`src/control/said.py`). Two things can rot: a
sentence nobody named, which a French page then prints in English, and a name no
catalogue holds. The first is held by reading the source; the second by asking
every catalogue for everything this build can send.
"""
import ast
import json
import pathlib
import re

import pytest

from src import app_perms, app_registry, conduct, config, power, update_service
from src.control import said
from src.transports.manager import TransportManager
from src.transports.registry import register_all

ROOT = pathlib.Path(__file__).resolve().parent.parent
LANGUAGES = ("en", "fr", "de", "ru", "zh", "pl", "sk")
CATALOGUE = {language: json.loads(
    (ROOT / "src" / "locales" / f"{language}.json").read_text(encoding="utf-8"))
    for language in LANGUAGES}

# Said in English on purpose: only a program that builds its own calls can meet
# these, or somebody whose files were changed by hand.
LEFT = {
    # `nmeshctl` and MCP build their own arguments; the console's are its own.
    "app and op are required",
    "nothing to change",
    "x.x is not open to this app",
    # A medium's own declaration is wrong: its author's to read.
    "unknown kind x",
    # The credential file exists and is unreadable: said on the machine itself.
    "x exists but cannot be read (x). Refusing to replace it — reset the password "
    "deliberately if that is what you want.",
}


# The same, for what replaces the program.
LEFT_UPDATES = {
    # A slice out of its turn: refused to the program that sends them.
    "this is not the next slice (x so far)",
    # `boot.py` run by hand, or by `install.sh`: said in that terminal.
    "x is not a file that can be read",
    "x cannot be read",
    "x holds no NMesh",
    "x/start.sh is the one of an installation: install from a fresh copy of NMesh",
    "x is older than x: to go back, roll back",
    "x holds no NMesh to take over",
    "the installation has no virtualenv to take over",
    # A file of the package itself, by its name.
    "x is too large",
}


def _words(node):
    """The sentence an expression builds, ``x`` where a value goes; ``None``
    when nothing in it is written down."""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.JoinedStr):
        return "".join(part.value if isinstance(part, ast.Constant) else "x"
                       for part in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _words(node.left), _words(node.right)
        return None if left is None and right is None else (left or "x") + (right or "x")
    return None


def _arms(node):
    if isinstance(node, ast.IfExp):
        yield from _arms(node.body)
        yield from _arms(node.orelse)
    elif (text := _words(node)) and " " in text:
        yield text


# The node is one class in several files: `src/node.py` and its parts.
NODE = ("src/node.py", *sorted(str(path.relative_to(ROOT))
                               for path in (ROOT / "src" / "mesh").glob("*.py")))


def _calls(path, *names):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    for call in ast.walk(tree):
        if isinstance(call, ast.Call) and getattr(
                call.func, "attr", getattr(call.func, "id", "")) in names:
            yield call


def _refusals():
    """Every sentence a control operation, a setting, a name, a password or a
    transport option can be refused with."""
    paths = [path.relative_to(ROOT) for path in
             sorted((ROOT / "src" / "control" / "modules").glob("*.py"))
             # Chunks and app pages: refused to the program that sends them.
             if path.name not in ("transfer.py", "web.py")]
    for path in (*paths, "src/config.py", "src/console_auth.py", "src/pseudo.py",
                 "src/transports/contract.py"):
        for call in _calls(path, "ControlError", "ConfigError", "PseudoError",
                           "CredentialError", "OptionError"):
            for argument in call.args:
                yield from _arms(argument)


def _told():
    """Every sentence the node tells of itself: the feed, the notice board, the
    connections it turned away, the joins that failed, the rules broken."""
    for path in NODE:
        for call in _calls(path, "_refuse_handshake"):
            if len(call.args) > 1:
                yield from _arms(call.args[1])
        for call in _calls(path, "note"):
            if ast.unparse(call.func) == "self._activity.note":
                yield from _arms(call.args[1])
        for found in ast.walk(ast.parse((ROOT / path).read_text(encoding="utf-8"))):
            if isinstance(found, ast.Dict):
                row = {key.value: value for key, value in zip(found.keys, found.values)
                       if isinstance(key, ast.Constant)}
                if "ok" in row and "reason" in row:
                    yield from _arms(row["reason"])
    for path in (*NODE, "src/data_connector.py"):
        for call in _calls(path, "raise_alert"):
            for value in (*call.args[1:2],
                          *(k.value for k in call.keywords if k.arg == "detail")):
                yield from _arms(value)
    yield from (conduct.UNREADABLE, conduct.MALFORMED, conduct.FALSE_RECORD,
                conduct.BAD_RELEASE, conduct.FROM_APP, conduct.REFUSED_HERE)


def _of_updates():
    """Every reason an update, its trial or its keys can end with."""
    yield from update_service.REASONS.values()
    for path, *names in (("src/update_service.py", "UpdateProblem"),
                         ("src/boot.py", "UpdateError"),
                         ("src/release_transfer.py", "TransferError"),
                         ("src/release_keys.py", "KeyFileError")):
        for call in _calls(path, *names):
            for argument in call.args:
                yield from _arms(argument)
    for call in _calls("src/update_service.py", "_tell"):
        if ast.unparse(call.args[0]) == "'error'":      # the others only reach the log
            yield from _arms(call.args[1])
    for call in _calls("src/boot.py", "_refuse"):
        yield from _arms(call.args[2])


class TestEverySentenceHasAName:
    def test_a_reason_about_an_update(self):
        found = set(_of_updates()) - {"stopped"}      # the node is leaving
        assert len(found) > 45, "the source is no longer read"
        assert {text for text in found if said.of(text) is None} == LEFT_UPDATES

    def test_a_refusal(self):
        found = set(_refusals())
        assert len(found) > 80, "the source is no longer read"
        assert {text for text in found if said._per_setting(text) is None} == LEFT

    def test_what_the_node_tells_of_itself(self):
        found = set(_told())
        assert len(found) > 40, "the source is no longer read"
        assert not {text for text in found if said.of(text) is None}


# -- everything a build can send has its words --------------------------------

def _jobs():
    for path in NODE:
        for call in _calls(path, "register"):
            if ast.unparse(call.func) == "self._activity.register":
                yield ast.literal_eval(call.args[0]).replace("-", "_")


def _transport_options():
    manager = register_all(TransportManager())
    for scheme, options in manager.options().items():
        for option in options:
            yield scheme, option


def _permissions(nodes=None):
    for entry in app_perms.PERMISSIONS if nodes is None else nodes:
        yield entry["name"]
        yield from _permissions(entry["children"])


def _key_part(name):
    """`keyPart` of `ui.py`."""
    return re.sub(r"[^a-z0-9]+", "_", name.lower())


def _link_stats():
    """What `BaseTransport.stats` of a medium that ships here reports, by name:
    the keys of the dicts its `stats` builds, and of what those are fed from."""
    for name in ("tcp", "udp", "veil", "spool"):
        tree = ast.parse((ROOT / "src" / "transports" / f"{name}.py").read_text(encoding="utf-8"))
        for function in ast.walk(tree):
            if getattr(function, "name", "") not in ("stats", "_kernel_view"):
                continue
            for found in ast.walk(function):
                if isinstance(found, ast.Dict):
                    yield from (key.value for key in found.keys)
                elif isinstance(found, ast.Subscript) and isinstance(found.ctx, ast.Store):
                    yield found.slice.value


def _awake():
    """What may keep a node awake (`MeshNode.note_awake`, `.hold_awake`)."""
    for path in ("src/webconsole.py", "src/data_connector.py"):
        for call in _calls(path, "_note_awake", "hold", "hold_awake"):
            if call.args and isinstance(call.args[0], ast.Constant):
                yield call.args[0].value


def _either(*keys):
    return keys


def _needed():
    for ident in said.IDS:
        yield _either("cause." + ident)
    for name in config.SETTINGS:
        if name != "language":          # `language.label` and `.help`, asked for by name
            yield _either("setting." + name)
            yield _either("setting_help." + name)
    for mode in config.UPDATE_MODES:
        yield _either(f"setting_choice.updates.{mode}")
    for step in power.PROFILES:
        yield _either(f"power_name.{step}")
        yield _either(f"power_text.{step}")
    for name in _permissions():
        yield _either("perm." + name)
        yield _either("perm_text." + name)
    for app in app_registry.BUILTIN_APPS:
        yield _either("app_name." + app["name"])
        yield _either("app_text." + app["name"])
        for asked in app["permissions"]:
            yield _either(f"app_why.{app['name']}.{asked['name']}", "app_why." + asked["name"])
    for scheme, option in _transport_options():
        for family in ("transport", "transport_help"):
            yield _either(f"{family}.{scheme}.{option['name']}", f"{family}.{option['name']}")
        if re.search(r"[a-z]{2}", option.get("placeholder") or ""):
            yield _either(f"transport_example.{option['name']}")
    for name in _link_stats():
        yield _either("link_stat." + _key_part(name))
    yield _either("link_stat.profile_default")
    for source in _awake():
        yield _either("awake." + _key_part(source))
    for job in _jobs():
        yield _either("job." + job)
        yield _either("job_wakes." + job)


NEEDED = tuple(_needed())
FAMILIES = ("cause", "setting", "setting_help", "setting_choice", "power_name", "power_text", "perm",
            "perm_text", "app_name", "app_text", "app_why", "transport",
            "transport_help", "transport_example", "link_stat", "awake", "job", "job_wakes")


@pytest.mark.parametrize("language", LANGUAGES)
def test_everything_this_build_can_send_has_its_words(language):
    held = CATALOGUE[language]
    assert not [keys for keys in NEEDED if not any(key in held for key in keys)]


def test_no_word_is_kept_for_what_nothing_sends():
    wanted = {key for keys in NEEDED for key in keys}
    assert not sorted(key for key in CATALOGUE["en"]
                      if key.split(".")[0] in FAMILIES and key not in wanted)


def test_every_family_was_really_asked_for():
    asked = {key.split(".")[0] for keys in NEEDED for key in keys}
    assert asked == set(FAMILIES)
    assert len(NEEDED) > 480


def test_a_sentence_asks_only_for_what_the_node_gives_with_it():
    """A hole nothing fills is printed as `{node}`, to a person."""
    given = {}
    for ident, text in said.SAID:
        holes = set(re.findall(r"\{([a-z]+)\}", text))
        given[ident] = given.get(ident, holes) & holes
    for language in LANGUAGES:
        for ident in said.IDS:
            asked = set(re.findall(r"\{([a-z_]+)\}", CATALOGUE[language]["cause." + ident]))
            assert asked <= given.get(ident, set()), (language, ident)


# -- recognising ---------------------------------------------------------------

class TestRecognising:
    def test_a_sentence_with_its_values(self):
        assert said.of("link up with ab12") == {"cause": "did_link_up",
                                                "with": {"node": "ab12"}}

    def test_a_sentence_inside_another(self):
        known = said.of("handshake refused: no challenge was pending")
        assert known == {"cause": "did_refused",
                         "with": {"why": {"cause": "hs_unasked", "with": {}}}}

    def test_a_refused_setting_says_which(self):
        document = said.lists({"rejected": ["console_port: port must be between 1 and 65535",
                                            "nothing like ours"]})
        first, second = document["rejected_said"]
        assert first["setting"] == "console_port" and "cause." + first["cause"] in CATALOGUE["en"]
        assert second is None

    def test_a_cause_already_given_is_kept(self):
        detail = said.refusal("the node did not answer", {"cause": "disk_full"})
        assert detail["cause"] == "disk_full"

    def test_what_the_node_holds_is_not_written_to(self):
        row = {"text": "link up with ab12"}
        assert "said" in said.beside(row, "text") and row == {"text": "link up with ab12"}

    @pytest.mark.parametrize("text", [
        None, 7, b"link up with x", "", " ", ["link up with x"], {}, "\x00",
        "link up with ", "x" * 10_000, "link up with " + "x" * 10_000,
        "Link up with x", "link up with x\n" * 100, "{node}", "{why}", "C1: ",
        "handshake refused: " * 60])
    def test_what_is_not_ours_is_left_alone(self, text):
        assert said.of(text) is None

    def test_nesting_is_bounded(self):
        deep, text = 0, "not stored — " * 20 + "the disk"
        known = said.of(text)
        while isinstance(known, dict):
            deep += 1
            known = known["with"].get("why")
        assert deep <= 3

    @pytest.mark.parametrize("detail", [None, 7, [], {"detail": {}}, {"rejected": 7},
                                        {"rejected": [7, None, {}]},
                                        {"problems": {"a": 7}}])
    def test_a_detail_of_any_shape(self, detail):
        assert isinstance(said.refusal("x", detail), dict)
