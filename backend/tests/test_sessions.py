"""Session token tests. No database required."""
import uuid

from itsdangerous import URLSafeTimedSerializer
from starlette.requests import Request

from app.config import get_settings
from app.services import sessions


def _req(cookie: str | None) -> Request:
    headers = []
    if cookie is not None:
        headers.append((b"cookie", f"{sessions.COOKIE_NAME}={cookie}".encode()))
    return Request({"type": "http", "headers": headers})


def test_round_trip():
    uid = uuid.uuid4()
    assert sessions.read_session(_req(sessions.create_session_token(uid))) == uid


def test_missing_cookie():
    assert sessions.read_session(_req(None)) is None


def test_tampered_token():
    tok = sessions.create_session_token(uuid.uuid4())
    assert sessions.read_session(_req(tok[:-2] + "xx")) is None


def test_wrong_salt_rejected():
    other = URLSafeTimedSerializer(get_settings().secret_key, salt="other")
    assert sessions.read_session(_req(other.dumps(str(uuid.uuid4())))) is None


def test_expired_token(monkeypatch):
    tok = sessions.create_session_token(uuid.uuid4())
    monkeypatch.setattr(sessions, "MAX_AGE_SECONDS", -1)
    assert sessions.read_session(_req(tok)) is None


def test_non_uuid_payload():
    s = URLSafeTimedSerializer(get_settings().secret_key, salt="warden-session")
    assert sessions.read_session(_req(s.dumps("not-a-uuid"))) is None
