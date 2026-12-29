"""The contacts, machine and package pages, as a browser runs them.

What is held here cannot be read off the source: a refusal announced as a
success, a late answer that replaces a later one, a value from another node that
becomes markup, a stranger wearing a contact's name. The scenarios are in
``people_pages_test.js``; each is its own test here. They need ``node`` with
Playwright and a Chromium, and are skipped where those are not installed, except in CI.
"""
import json
import pathlib
import subprocess

import pytest

from src import i18n, webassets
from tests.browser_kit import NODE, browser_env

# One browser for the lot: the scenarios share the run, so they share a worker.
pytestmark = [pytest.mark.xdist_group("people_pages"), pytest.mark.timeout(420)]
SUITE = pathlib.Path(__file__).with_name("people_pages_test.js")


@pytest.fixture(scope="module")
def outcomes(tmp_path_factory):
    """Every scenario run once: ``{name: error}``, empty where it held."""
    env = browser_env()
    root = tmp_path_factory.mktemp("pages")
    for name, held in (("contacts", "contacts"), ("node", "node"), ("package", "pkg")):
        for kind in ("html", "css", "js"):
            (root / f"{name}.{kind}").write_text(
                getattr(webassets, f"{held}_{kind}".upper()), encoding="utf-8")
    (root / "theme.js").write_text(webassets.ui.THEME_JS, encoding="utf-8")
    (root / "i18n.js").write_text(
        'window.NMESH_LANG="en";window.NMESH_I18N=' + json.dumps(i18n.bundle("en")) + ";",
        encoding="utf-8")
    ran = subprocess.run([NODE, str(SUITE), str(root)], capture_output=True, text=True,
                         timeout=400, env=env)
    rows = [json.loads(line) for line in ran.stdout.splitlines() if line.startswith("{")]
    assert rows, ran.stdout + ran.stderr
    return {row["name"]: row["error"] for row in rows}


# Named one by one, so that a scenario dropped from the suite is a test that
# fails rather than one that quietly stops being asked.
SCENARIOS = """
simple_view_says_who_and_what_and_no_number
a_machine_nobody_met_says_so
chat_knowing_nothing_leaves_the_card_standing
an_app_started_since_has_its_button_and_a_stopped_one_does_not
nothing_a_node_says_becomes_markup
a_measurement_that_is_markup_is_text
a_shape_no_node_sends_is_said
a_stranger_wearing_a_contacts_name_is_marked
a_contact_is_called_what_its_person_calls_it
the_test_says_what_the_node_answered
forget_names_the_machine_and_a_refusal_is_not_success
asking_to_manage_is_three_levels
rights_read_as_the_level_they_amount_to
the_last_machine_opened_is_the_one_drawn
a_node_being_added_survives_the_next_read
leaving_an_unsaved_contact_asks
a_late_search_does_not_replace_the_later_one
a_name_already_taken_is_marked_in_the_results
an_offer_says_who_with_the_identifier
a_refused_move_is_not_success
an_import_says_everything_it_left_out
a_file_with_no_contact_says_so
a_change_the_owner_has_not_received_is_marked
what_a_contact_holds_is_text
two_contents_under_one_version_is_a_danger
a_refused_unsubscribe_is_not_success
what_an_install_did_stays_on_screen
the_version_shown_is_the_one_asked_for
nmesh_itself_is_not_installed_from_a_package
how_many_keys_must_agree_is_kept
what_a_package_says_is_text
""".split()


@pytest.mark.parametrize("name", SCENARIOS)
def test_the_page(outcomes, name):
    assert name in outcomes, "the scenario did not run"
    assert not outcomes[name], outcomes[name]


def test_every_scenario_is_named_here(outcomes):
    assert sorted(outcomes) == sorted(SCENARIOS)
