"""TOTP and backup codes are single-use and attempt-capped.

A code that verified once (login challenge, reauth, disable, backup
regeneration) must not verify again inside its validity window, a
backup code works exactly once, and repeated wrong guesses lock
verification instead of allowing unlimited online guessing.
"""

import pyotp
import pytest

from app.services import two_factor


def _enrolled_user(db_session, email="totp@example.com"):
    db_session.set(
        "users",
        "user-1",
        {"id": "user-1", "email": email, "is_active": True},
    )
    setup = two_factor.start_setup(db_session, "user-1")
    codes = two_factor.verify_setup(
        db_session, "user-1", pyotp.TOTP(setup["secret"]).now()
    )
    return setup["secret"], codes


def test_totp_code_cannot_be_replayed(db_session):
    secret, _ = _enrolled_user(db_session)
    code = pyotp.TOTP(secret).now()
    assert two_factor.verify_challenge_code(db_session, "user-1", code) is True
    # Same digits again, still inside the validity window: refused.
    assert two_factor.verify_challenge_code(db_session, "user-1", code) is False


def test_backup_code_single_use(db_session):
    _, codes = _enrolled_user(db_session)
    assert two_factor.verify_challenge_code(db_session, "user-1", codes[0]) is True
    assert two_factor.verify_challenge_code(db_session, "user-1", codes[0]) is False
    assert two_factor.get_status(db_session, "user-1")["backup_codes_remaining"] == 9


def test_wrong_codes_lock_verification(db_session):
    secret, codes = _enrolled_user(db_session)
    good = pyotp.TOTP(secret).now()
    wrong = "000000" if good != "000000" else "111111"
    for _ in range(two_factor.MAX_FAILED_ATTEMPTS):
        assert two_factor.verify_challenge_code(db_session, "user-1", wrong) is False
    # Locked: even the right TOTP and a valid backup code fail now.
    assert two_factor.verify_challenge_code(db_session, "user-1", good) is False
    assert two_factor.verify_challenge_code(db_session, "user-1", codes[0]) is False


def test_verify_setup_replay_cannot_mint_backup_codes(db_session):
    secret, _ = _enrolled_user(db_session)
    # No pending secret any more, so confirming setup again with the
    # same code must not hand out a fresh set of backup codes.
    with pytest.raises(two_factor.TwoFactorError):
        two_factor.verify_setup(db_session, "user-1", pyotp.TOTP(secret).now())
    assert two_factor.get_status(db_session, "user-1")["backup_codes_remaining"] == 10


def test_disable_consumes_code_and_clears_state(db_session):
    secret, _ = _enrolled_user(db_session)
    code = pyotp.TOTP(secret).now()
    two_factor.disable(db_session, "user-1", code)
    assert two_factor.is_enabled(db_session, "user-1") is False
    raw = db_session.get("users", "user-1")
    assert raw.get("totp_last_counter") is None
    assert raw.get("totp_failed_attempts") == 0
