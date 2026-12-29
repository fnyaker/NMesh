import time
import hmac
import hashlib
from unittest.mock import patch
import pytest
from src.invite import time as invite_time, InviteManager, compute_response
from src.mesh.constants import _INVITE_SOURCE_FAILURES, _INVITE_SOURCE_WINDOW


class TestGenerateCode:
    def test_code_is_10_chars(self):
        im = InviteManager()
        assert len(im.generate_code()) == 10

    def test_code_is_alphanumeric(self):
        im = InviteManager()
        assert im.generate_code().isalnum()

    def test_codes_are_unique(self):
        im = InviteManager()
        codes = {im.generate_code() for _ in range(20)}
        assert len(codes) == 20

    def test_has_code_after_generate(self):
        im = InviteManager()
        im.generate_code()
        assert im.has_code()

    def test_no_code_initially(self):
        assert not InviteManager().has_code()


class TestChallenge:
    def test_challenge_is_32_bytes(self):
        im = InviteManager()
        assert len(im.generate_challenge()) == 32

    def test_challenges_are_unique(self):
        im = InviteManager()
        assert im.generate_challenge() != im.generate_challenge()


class TestVerifyResponse:
    def test_correct_response_accepted(self):
        im = InviteManager()
        code = im.generate_code()
        challenge = im.generate_challenge()
        response = compute_response(code, challenge)
        assert im.verify_response(challenge, response)

    def test_wrong_response_rejected(self):
        im = InviteManager()
        im.generate_code()
        challenge = im.generate_challenge()
        assert not im.verify_response(challenge, b"wrong")

    def test_no_code_rejects_all(self):
        im = InviteManager()
        challenge = im.generate_challenge()
        response = compute_response("anycode", challenge)
        assert not im.verify_response(challenge, response)

    def test_single_use(self):
        im = InviteManager()
        code = im.generate_code()
        challenge = im.generate_challenge()
        response = compute_response(code, challenge)
        assert im.verify_response(challenge, response)
        im.consume(challenge, response)
        assert not im.verify_response(challenge, response)

    def test_multiple_codes_each_single_use(self):
        im = InviteManager()
        code1 = im.generate_code()
        code2 = im.generate_code()
        challenge = im.generate_challenge()
        r1 = compute_response(code1, challenge)
        r2 = compute_response(code2, challenge)
        assert im.verify_response(challenge, r1)
        assert im.verify_response(challenge, r2)
        im.consume(challenge, r1)
        assert not im.verify_response(challenge, r1)
        assert im.verify_response(challenge, r2)


class TestExpiry:
    def test_code_valid_within_5_minutes(self):
        im = InviteManager()
        code = im.generate_code()
        challenge = im.generate_challenge()
        response = compute_response(code, challenge)
        assert im.verify_response(challenge, response)

    def test_code_expired_after_5_minutes(self):
        im = InviteManager()
        code = im.generate_code()
        challenge = im.generate_challenge()
        response = compute_response(code, challenge)
        with patch('src.invite.time') as mock_time:
            mock_time.return_value = time.time() + 301
            assert not im.verify_response(challenge, response)


class TestRateLimit:
    """Counted per source. What it means for everybody else on the node is in
    `test_invitation_limits.py`."""

    def _fail(self, manager, times, source=b"a"):
        for _ in range(times):
            manager.record_failure(source)

    def test_not_locked_initially(self):
        assert not InviteManager().is_locked_out(b"a")

    def test_not_locked_just_under_the_limit(self):
        im = InviteManager()
        self._fail(im, _INVITE_SOURCE_FAILURES - 1)
        assert not im.is_locked_out(b"a")

    def test_locked_at_the_limit_and_nobody_else_is(self):
        im = InviteManager()
        self._fail(im, _INVITE_SOURCE_FAILURES)
        assert im.is_locked_out(b"a")
        assert not im.is_locked_out(b"b")

    def test_lockout_expires_and_starts_over(self):
        im = InviteManager()
        self._fail(im, _INVITE_SOURCE_FAILURES)
        with patch('src.invite.time') as mock_time:
            mock_time.return_value = time.time() + _INVITE_SOURCE_WINDOW + 1
            assert not im.is_locked_out(b"a")
            im.record_failure(b"a")
            assert not im.is_locked_out(b"a")

    def test_a_right_answer_is_right_whatever_others_have_sent(self):
        im = InviteManager()
        code = im.generate_code()
        self._fail(im, _INVITE_SOURCE_FAILURES * 10)
        challenge = im.generate_challenge()
        assert im.verify_response(challenge, compute_response(code, challenge))


class TestExpiryIsEnforcedEverywhere:
    """The pool was pruned only inside `verify_response`, so expired codes
    accumulated for the life of the process and anything else looking at
    `_codes` saw them as live."""

    def test_live_codes_purges_what_has_run_out(self, monkeypatch):
        manager = InviteManager()
        code = manager.generate_code(ttl=1)
        assert manager.live_codes() == [code]
        monkeypatch.setattr("src.invite.time", lambda: invite_time() + 3600)
        assert manager.live_codes() == []
        assert manager._codes == {}          # forgotten, not merely hidden

    def test_has_code_asks_the_same_question(self, monkeypatch):
        manager = InviteManager()
        manager.generate_code(ttl=1)
        assert manager.has_code()
        monkeypatch.setattr("src.invite.time", lambda: invite_time() + 3600)
        assert not manager.has_code()
