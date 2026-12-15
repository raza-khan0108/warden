import uuid

from fastapi import Request
from itsdangerous import BadSignature, URLSafeTimedSerializer

from app.config import get_settings

COOKIE_NAME = "warden_session"
MAX_AGE_SECONDS = 60 * 60 * 24 * 14


def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(get_settings().secret_key, salt="warden-session")


def create_session_token(user_id: uuid.UUID) -> str:
    return _serializer().dumps(str(user_id))


def read_session(request: Request) -> uuid.UUID | None:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return None
    try:
        return uuid.UUID(_serializer().loads(token, max_age=MAX_AGE_SECONDS))
    except (BadSignature, ValueError):
        return None
