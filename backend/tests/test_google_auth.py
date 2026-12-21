from urllib.parse import parse_qs, urlparse

from sqlalchemy import func, select

from app.api.auth import STATE_COOKIE
from app.models import Membership, Organization, Role, User
from app.services.google_oauth import FakeGoogleOAuthClient
from app.services.sessions import COOKIE_NAME


def _start(client):
    r = client.get("/auth/google/login")
    assert r.status_code == 302
    return parse_qs(urlparse(r.headers["location"]).query)["state"][0]


def _login(client, code="fake:sub-1:Gina"):
    return client.get("/auth/google/callback", params={"code": code, "state": _start(client)})


def test_providers_all_true_in_test(client):
    assert client.get("/auth/providers").json() == {"github": True, "google": True}


def test_google_login_sets_state_cookie(client):
    r = client.get("/auth/google/login")
    assert r.status_code == 302 and STATE_COOKIE in r.cookies


def test_google_callback_creates_user_session_and_redirects_home(db, client):
    r = _login(client)
    assert r.status_code == 302
    assert r.headers["location"] == "http://frontend.test/home"
    assert COOKIE_NAME in client.cookies
    me = client.get("/me").json()
    assert me["login"] == "Gina" and me["github_id"] is None
    u = db.scalar(select(User).where(User.google_sub == "sub-1"))
    assert u is not None and u.email == "sub-1@example.com"


def test_unverified_email_not_stored(db, client):
    _login(client, "fake:sub-2:Bob:unverified")
    assert db.scalar(select(User).where(User.google_sub == "sub-2")).email is None


def test_google_state_mismatch_and_missing(client):
    _start(client)
    r = client.get("/auth/google/callback", params={"code": "fake", "state": "wrong"})
    assert r.status_code == 400
    client.cookies.clear()
    r = client.get("/auth/google/callback", params={"code": "fake", "state": "x"})
    assert r.status_code == 400
    r = client.get("/auth/google/callback", params={"code": "fake"})
    assert r.status_code == 400


def test_google_error_redirects_to_login(client):
    r = client.get("/auth/google/callback", params={"error": "access_denied"})
    assert r.status_code == 302
    assert r.headers["location"] == "http://frontend.test/login?error=access_denied"


def test_google_bad_code(db, client):
    r = _login(client, "nope")
    assert r.status_code == 400


def _workspaces(db, user):
    return db.scalar(
        select(func.count()).select_from(Organization)
        .join(Membership, Membership.org_id == Organization.id)
        .where(Membership.user_id == user.id, Organization.is_personal.is_(True))
    )


def test_first_login_one_workspace_repeat_none(db, client):
    _login(client)
    u = db.scalar(select(User).where(User.google_sub == "sub-1"))
    assert _workspaces(db, u) == 1
    m = db.scalar(select(Membership).where(Membership.user_id == u.id))
    assert m.role == Role.owner
    first = client.get("/me/workspace").json()["org_id"]
    _login(client)
    _login(client)
    assert _workspaces(db, u) == 1
    assert db.scalar(select(func.count()).select_from(Organization)) == 1
    assert client.get("/me/workspace").json()["org_id"] == first


def test_github_login_also_creates_workspace_and_redirects_home(db, client):
    r = client.get("/auth/github/login")
    state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
    r = client.get("/auth/github/callback", params={"code": "fake:9:octo", "state": state})
    assert r.headers["location"].endswith("/home")
    u = db.scalar(select(User).where(User.github_id == 9))
    assert _workspaces(db, u) == 1
    org = db.scalar(select(Organization))
    assert org.slug == "octo" and org.is_personal


def test_slug_collision_gets_suffix(db, client, make_user, make_org):
    other = make_user("octo")
    make_org(other, slug="octo")
    r = client.get("/auth/github/login")
    state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
    client.get("/auth/github/callback", params={"code": "fake:10:octo", "state": state})
    slugs = {o.slug for o in db.scalars(select(Organization))}
    assert len(slugs) == 2 and "octo" in slugs


def test_me_workspace_requires_auth_and_creates_if_missing(db, client, client_for, make_user):
    assert client.get("/me/workspace").status_code == 401
    u = make_user("nows")
    c = client_for(u)
    org_id = c.get("/me/workspace").json()["org_id"]
    assert _workspaces(db, u) == 1
    assert c.get("/me/workspace").json()["org_id"] == org_id


def test_fake_client_deterministic():
    g = FakeGoogleOAuthClient().exchange_code("fake:abc:Zed")
    assert (g.sub, g.name) == ("abc", "Zed")
