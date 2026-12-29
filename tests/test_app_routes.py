"""The routes a program is offered are the ones the pages really call
(`src/app_web.py`), whatever helper a page goes through — less the ones that
only a person may answer."""
import re

import pytest

from src import app_web, webassets
from src.webconsole import _WebSurface

_PAGES = {"chat": webassets.CHAT_JS, "contacts": webassets.CONTACTS_JS,
          "fleet": webassets.FLEET_JS + webassets.TERM_JS}


@pytest.mark.parametrize("app", _PAGES)
def test_every_call_written_whole_in_a_page_is_read(app):
    bundle = _PAGES[app]
    called = set(re.findall(r'\b\w+\(\s*"(/api/' + app + r'/[a-z\-/]+)[?"]', bundle))
    assert called
    read = {path for _method, path in app_web.routes_in(bundle, f"/api/{app}/")}
    assert called - read == set()


def test_a_pages_own_door_for_a_change_is_a_post():
    assert app_web.routes_in('ask("/api/fleet/deny", {node}); change("/api/fleet/x-y", {});',
                             "/api/fleet/") == (
        ("POST", "/api/fleet/deny"), ("POST", "/api/fleet/x-y"))


def test_a_program_is_not_offered_what_a_person_must_answer():
    class Console:
        def _apps(self):
            return [{"id": "fleet", "name": "Fleet", "path": "/fleet"}]

    offered = {route["path"] for route in _WebSurface(Console()).routes()[0]["routes"]}
    assert "/api/fleet/deny" in offered
    assert not offered & {"/api/fleet/approve", "/api/fleet/caps-set",
                          "/api/fleet/provision", "/api/fleet/password"}
