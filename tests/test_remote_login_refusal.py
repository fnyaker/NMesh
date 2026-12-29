"""What a person reads when the console of another machine refuses the sign-in."""

import pytest

from src.apps.fleet_web import _login_refusal


@pytest.mark.parametrize("data, said", [
    ({"error": "locked", "retry_after": 30},
     "too many attempts on that console, try again in 30 s"),
    ({"error": "locked", "retry_after": "<b>"},
     "too many attempts on that console, try again later"),
    ({"error": "locked", "retry_after": True},
     "too many attempts on that console, try again later"),
    ({"error": "busy", "retry_after": 1},
     "that console is busy, try again in a moment"),
    ({"error": "invalid password"}, "invalid password"),
    ({}, "that password was refused"),
    ({"error": "x" * 5000}, "x" * 200),
])
def test_it_is_a_sentence_and_bounded(data, said):
    assert _login_refusal(data) == said
