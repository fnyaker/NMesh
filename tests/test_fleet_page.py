"""The fleet page and the full-screen terminal, as a browser runs them.

What is held here cannot be read off the source: a refusal announced as a
success, an answer that lands after the operator has moved to another machine,
a value from a managed node that becomes markup. The scenarios are in
``fleet_page_test.js``; each is its own test here. They need ``node`` with
Playwright and a Chromium, and are skipped where those are not installed, except in CI.
"""
import json
import pathlib
import subprocess

import pytest

from src import i18n, webassets
from tests.browser_kit import NODE, browser_env

# One browser for the lot: the scenarios share the run, so they share a worker.
pytestmark = [pytest.mark.xdist_group("fleet_page"), pytest.mark.timeout(420)]
SUITE = pathlib.Path(__file__).with_name("fleet_page_test.js")


@pytest.fixture(scope="module")
def outcomes(tmp_path_factory):
    """Every scenario run once: ``{name: error}``, empty where it held."""
    env = browser_env()
    root = tmp_path_factory.mktemp("pages")
    for name in ("fleet", "term"):
        for kind in ("html", "css", "js"):
            (root / f"{name}.{kind}").write_text(
                getattr(webassets, f"{name}_{kind}".upper()), encoding="utf-8")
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
a_deployment_with_no_network_to_join_stops_first
a_far_deployment_with_no_network_to_join_says_so
an_invitation_that_could_not_be_made_says_why_in_this_pages_words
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
an_upload_refused_as_already_there_asks
a_stack_of_that_name_is_replaced_only_when_asked
a_key_that_changed_is_compared_again
a_key_that_changed_is_compared_again_remotely
a_failed_installation_says_what_to_do
the_nodes_own_container_and_stack_are_left_alone
what_nobody_would_have_known_is_said
shell_picker_keeps_a_connected_machine_that_left_the_list
files_follow_the_machine_shown
an_upload_over_a_file_asks_first
a_late_close_does_not_answer_the_next_question
an_upload_checks_what_is_there_now
an_upload_into_a_cut_listing_asks
rights_are_three_levels_and_a_warning
the_levels_a_console_says_are_the_ones_used
both_directions_are_said_apart
an_unanswered_question_can_be_asked_again
an_unknown_key_is_shown_before_the_password_goes
a_machine_that_shows_no_key_gets_no_password
a_port_kept_on_the_machine_stays_there
a_port_not_understood_sends_nothing
a_container_window_waits_for_its_answer
a_stack_window_closed_by_hand_still_says_how_it_ended
stopping_a_container_asks_with_both_names
two_quick_ticks_both_hold
a_tick_that_was_refused_says_so_and_goes_back
a_list_that_did_not_change_is_not_rebuilt
a_card_says_what_is_done_about_its_log
a_refused_group_stays_on_screen
a_paste_is_text_and_never_a_key
several_lines_are_not_run_unasked
a_long_paste_arrives_whole_and_in_order
keys_that_did_not_arrive_are_said
a_flood_of_output_leaves_the_page_alive
signing_in_again_keeps_the_one_session
the_rail_shows_where_the_page_is
what_was_unfolded_stays_open_when_the_card_is_drawn_again
""".split()


@pytest.mark.parametrize("name", SCENARIOS)
def test_the_page(outcomes, name):
    assert name in outcomes, "the scenario did not run"
    assert not outcomes[name], outcomes[name]


def test_every_scenario_is_named_here(outcomes):
    assert sorted(outcomes) == sorted(SCENARIOS)
