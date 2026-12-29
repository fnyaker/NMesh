"""The fleet page and the full-screen terminal, as a browser runs them.

What is held here cannot be read off the source: a refusal announced as a
success, an answer that lands after the operator has moved to another machine,
a value from a managed node that becomes markup. The scenarios are in
``fleet_page_test.js``; each is its own test here. They need ``node`` with
Playwright and a Chromium, and are skipped where those are not installed.
"""
import json
import os
import pathlib
import shutil
import subprocess

import pytest

from src import i18n, webassets

NODE = shutil.which("node")
# One browser for the lot: the scenarios share the run, so they share a worker.
pytestmark = [pytest.mark.xdist_group("fleet_page"), pytest.mark.timeout(420)]
SUITE = pathlib.Path(__file__).with_name("fleet_page_test.js")


def _environment() -> dict:
    """The environment `node` finds Playwright in, globally installed or not."""
    env = dict(os.environ)
    npm = shutil.which("npm")
    if npm:
        found = subprocess.run([npm, "root", "-g"], capture_output=True, text=True,
                               timeout=30).stdout.strip()
        env["NODE_PATH"] = os.pathsep.join(filter(None, [env.get("NODE_PATH"), found]))
    return env


def _playwright() -> bool:
    if NODE is None:
        return False
    probe = ("const {chromium} = require('playwright');"
             "process.exit(require('fs').existsSync(chromium.executablePath()) ? 0 : 1)")
    return subprocess.run([NODE, "-e", probe], capture_output=True, timeout=30,
                          env=_environment()).returncode == 0


@pytest.fixture(scope="module")
def outcomes(tmp_path_factory):
    """Every scenario run once: ``{name: error}``, empty where it held."""
    if not _playwright():
        pytest.skip("node with playwright and chromium is needed to run the pages")
    root = tmp_path_factory.mktemp("pages")
    for name in ("fleet", "term"):
        for kind in ("html", "css", "js"):
            (root / f"{name}.{kind}").write_text(
                getattr(webassets, f"{name}_{kind}".upper()), encoding="utf-8")
    (root / "i18n.js").write_text(
        'window.NMESH_LANG="en";window.NMESH_I18N=' + json.dumps(i18n.bundle("en")) + ";",
        encoding="utf-8")
    ran = subprocess.run([NODE, str(SUITE), str(root)], capture_output=True, text=True,
                         timeout=400, env=_environment())
    rows = [json.loads(line) for line in ran.stdout.splitlines() if line.startswith("{")]
    assert rows, ran.stdout + ran.stderr
    return {row["name"]: row["error"] for row in rows}


# Named one by one, so that a scenario dropped from the suite is a test that
# fails rather than one that quietly stops being asked.
SCENARIOS = """
approve_with_nothing_ticked_cannot_be_sent
approve_refused_is_not_success
approve_refused_with_a_200_is_not_success
deny_and_revoke_refused_are_not_success
operator_rights_cannot_be_applied_empty
deploy_with_no_capability_cannot_be_sent
the_last_right_asks_first
a_right_that_is_not_the_last_does_not_ask
an_invitation_draws_squares_and_nothing_else
scan_refused_here
scan_refused_remotely
scan_refused_by_the_far_node_says_so
scan_answer_for_another_machine_is_not_shown
a_malformed_scan_costs_only_its_own_rows
deployment_refused_says_why
docker_late_answer_stays_with_its_machine
docker_late_lists_stay_with_their_machine
docker_late_check_stays_with_its_machine
docker_update_result_stays_with_its_machine
docker_machine_that_lost_the_right_is_not_acted_on_under_another_name
docker_rows_that_are_not_rows_cost_only_themselves
a_network_count_that_is_markup_is_text
nothing_a_machine_says_is_markup_text
nothing_a_machine_says_is_markup_numbers
malformed_status_numbers_costs_only_its_own_card
malformed_status_nested_costs_only_its_own_card
malformed_status_scalar_costs_only_its_own_card
malformed_the_card_costs_only_its_own_card
malformed_operator_or_request_costs_only_its_own_card
shell_shown_is_the_shell_typed_into_fleet
shell_ended_is_not_reopened_under_another_name_fleet
shell_shown_is_the_shell_typed_into_term
shell_ended_is_not_reopened_under_another_name_term
shell_late_output_stays_with_its_session
shell_unsent_keys_do_not_follow_to_another_machine
shell_closed_while_opening_leaves_nothing_behind
shell_picker_keeps_a_connected_machine_that_left_the_list
files_follow_the_machine_shown
an_upload_over_a_file_asks_first
an_upload_checks_what_is_there_now
an_upload_into_a_cut_listing_asks
""".split()


@pytest.mark.parametrize("name", SCENARIOS)
def test_the_page(outcomes, name):
    assert name in outcomes, "the scenario did not run"
    assert not outcomes[name], outcomes[name]


def test_every_scenario_is_named_here(outcomes):
    assert sorted(outcomes) == sorted(SCENARIOS)
