from urllib.parse import parse_qs, urlparse

from app.api.auth import STATE_COOKIE
from app.models import User
from app.services.sessions import COOKIE_NAME


def _start(client, code="fake"):
    r = client.get("/auth/github/login")
    assert r.status_code == 302
    state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
    return state


def test_login_sets_state_cookie_and_redirects(client):
    r = client.get("/auth/github/login")
    assert r.status_code == 302
    assert STATE_COOKIE in r.cookies
    assert "state=" in r.headers["location"]


def test_full_fake_login_flow(db, client):
    state = _start(client)
    r = client.get("/auth/github/callback", params={"code": "fake:77:octo", "state": state})
    assert r.status_code == 302
    assert r.headers["location"].endswith("/orgs")
    assert COOKIE_NAME in client.cookies
    me = client.get("/me")
    assert me.status_code == 200
    assert me.json()["login"] == "octo"
    assert me.json()["github_id"] == 77
    # state cookie cleared
    assert client.cookies.get(STATE_COOKIE) in (None, "")


def test_relogin_upserts_not_duplicates(db, client):
    for _ in range(2):
        state = _start(client)
        client.get("/auth/github/callback", params={"code": "fake:5:same", "state": state})
    assert db.query(User).filter(User.github_id == 5).count() == 1


def test_callback_bad_state(client):
    _start(client)
    r = client.get("/auth/github/callback", params={"code": "fake", "state": "wrong"})
    assert r.status_code == 400


def test_callback_missing_state_cookie(client):
    r = client.get("/auth/github/callback", params={"code": "fake", "state": "x"})
    assert r.status_code == 400


def test_callback_tampered_cookie(client):
    state = _start(client)
    client.cookies.clear()
    client.cookies.set(STATE_COOKIE, "garbage")
    r = client.get("/auth/github/callback", params={"code": "fake", "state": state})
    assert r.status_code == 400


def test_callback_bad_code(db, client):
    state = _start(client)
    r = client.get("/auth/github/callback", params={"code": "nope", "state": state})
    assert r.status_code == 400


def test_me_requires_cookie(client):
    assert client.get("/me").status_code == 401


def test_me_rejects_garbage_cookie(client):
    client.cookies.set(COOKIE_NAME, "garbage")
    assert client.get("/me").status_code == 401


def test_me_unknown_user(client):
    import uuid

    from app.services.sessions import create_session_token

    client.cookies.set(COOKIE_NAME, create_session_token(uuid.uuid4()))
    # needs DB lookup
    assert client.get("/me").status_code == 401


def test_logout_clears_session(db, client):
    state = _start(client)
    client.get("/auth/github/callback", params={"code": "fake", "state": state})
    assert client.get("/me").status_code == 200
    r = client.post("/auth/logout")
    assert r.status_code == 204
    assert client.get("/me").status_code == 401
