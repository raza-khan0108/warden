import hashlib
import hmac
import json
import uuid
from urllib.parse import parse_qs, urlparse

from sqlalchemy import select

from app.api import github as gh_api
from app.models import Integration, Role

SECRET = "whsec-test"


def _sign(body: bytes, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _post_hook(client, payload, event="installation", sig=None, secret=SECRET):
    body = json.dumps(payload).encode()
    headers = {
        "X-GitHub-Event": event,
        "X-Hub-Signature-256": sig if sig is not None else _sign(body, secret),
        "Content-Type": "application/json",
    }
    return client.post("/github/webhook", content=body, headers=headers)


# ---- webhook: signature paths need no DB rows ----

def test_webhook_bad_signature_401(client):
    r = _post_hook(client, {"action": "deleted"}, sig="sha256=deadbeef")
    assert r.status_code == 401


def test_webhook_missing_signature_401(client):
    r = client.post("/github/webhook", content=b"{}", headers={"X-GitHub-Event": "ping"})
    assert r.status_code == 401


def test_webhook_wrong_secret_401(client):
    assert _post_hook(client, {"a": 1}, secret="other").status_code == 401


def test_webhook_unset_secret_401(client, settings, monkeypatch):
    monkeypatch.setattr(settings, "github_webhook_secret", "")
    # Even a signature computed with the empty secret must be refused.
    body = b"{}"
    r = client.post(
        "/github/webhook",
        content=body,
        headers={"X-Hub-Signature-256": _sign(body, ""), "X-GitHub-Event": "ping"},
    )
    assert r.status_code == 401


def test_webhook_other_event_ignored(client):
    r = _post_hook(client, {"zen": "x"}, event="star")
    assert r.status_code == 200 and r.json() == {"status": "ignored"}


def test_webhook_malformed_installation_payload_400(client):
    assert _post_hook(client, {"action": "deleted"}).status_code == 400


def test_webhook_created_handled_no_db_write(client):
    r = _post_hook(client, {"action": "created", "installation": {"id": 1}})
    assert r.status_code == 200 and r.json() == {"status": "handled"}


def test_webhook_unknown_action_ignored(client):
    # `suspend` is handled since Phase B (installation reconcile); use a truly unknown action.
    r = _post_hook(client, {"action": "frobnicate", "installation": {"id": 1}})
    assert r.json() == {"status": "ignored"}


# ---- webhook: DB ----

def test_webhook_deleted_removes_row(db, client, make_user, make_org):
    org = make_org(make_user())
    db.add(Integration(org_id=org.id, type="github", installation_id=555))
    db.commit()
    r = _post_hook(client, {"action": "deleted", "installation": {"id": 555}})
    assert r.status_code == 200 and r.json() == {"status": "handled"}
    db.expire_all()
    assert db.scalar(select(Integration).where(Integration.installation_id == 555)) is None


def test_webhook_deleted_leaves_other_installations(db, client, make_user, make_org):
    a, b = make_user(), make_user()
    oa, ob = make_org(a), make_org(b)
    db.add_all(
        [
            Integration(org_id=oa.id, type="github", installation_id=1),
            Integration(org_id=ob.id, type="github", installation_id=2),
        ]
    )
    db.commit()
    _post_hook(client, {"action": "deleted", "installation": {"id": 1}})
    db.expire_all()
    assert [i.installation_id for i in db.scalars(select(Integration))] == [2]


# ---- install redirect ----

def test_install_redirect_owner(client_for, make_user, make_org):
    u = make_user()
    org = make_org(u)
    r = client_for(u).get(f"/orgs/{org.id}/github/install")
    assert r.status_code == 302
    loc = urlparse(r.headers["location"])
    assert loc.netloc == "github.com"
    assert loc.path == "/apps/warden-test/installations/new"
    assert "state" in parse_qs(loc.query)


def test_install_member_forbidden(client_for, make_user, make_org, add_member):
    o, m = make_user(), make_user()
    org = make_org(o)
    add_member(org, m)
    assert client_for(m).get(f"/orgs/{org.id}/github/install").status_code == 403


def test_install_non_member_forbidden(client_for, make_user, make_org):
    o, x = make_user(), make_user()
    org = make_org(o)
    assert client_for(x).get(f"/orgs/{org.id}/github/install").status_code == 403


def test_install_unauthenticated_401(client):
    assert client.get(f"/orgs/{uuid.uuid4()}/github/install").status_code == 401


def test_install_503_when_slug_unset(client_for, make_user, make_org, settings, monkeypatch):
    monkeypatch.setattr(settings, "github_app_slug", "")
    u = make_user()
    org = make_org(u)
    assert client_for(u).get(f"/orgs/{org.id}/github/install").status_code == 503


# ---- install callback ----

def _state(client, org_id) -> str:
    r = client.get(f"/orgs/{org_id}/github/install")
    return parse_qs(urlparse(r.headers["location"]).query)["state"][0]


def test_callback_valid_binds_installation(db, client_for, make_user, make_org):
    u = make_user()
    org = make_org(u)
    c = client_for(u)
    st = _state(c, org.id)
    r = c.get("/github/install/callback", params={"installation_id": 99, "state": st})
    assert r.status_code == 302
    assert r.headers["location"].endswith("/orgs")
    row = db.scalar(select(Integration).where(Integration.org_id == org.id))
    assert row.installation_id == 99 and row.type == "github"


def test_callback_rebind_same_org_updates(db, client_for, make_user, make_org):
    u = make_user()
    org = make_org(u)
    c = client_for(u)
    for iid in (1, 2):
        r = c.get(
            "/github/install/callback", params={"installation_id": iid, "state": _state(c, org.id)}
        )
        assert r.status_code == 302
    db.expire_all()
    rows = list(db.scalars(select(Integration).where(Integration.org_id == org.id)))
    assert [r.installation_id for r in rows] == [2]


def test_callback_bad_state_400(client_for, make_user):
    r = client_for(make_user()).get(
        "/github/install/callback", params={"installation_id": 1, "state": "junk"}
    )
    assert r.status_code == 400


def test_callback_expired_state_400(client_for, make_user, make_org, monkeypatch):
    u = make_user()
    org = make_org(u)
    c = client_for(u)
    st = _state(c, org.id)
    monkeypatch.setattr(gh_api, "STATE_MAX_AGE", -1)
    r = c.get("/github/install/callback", params={"installation_id": 1, "state": st})
    assert r.status_code == 400


def test_callback_requires_auth(client):
    r = client.get("/github/install/callback", params={"installation_id": 1, "state": "x"})
    assert r.status_code == 401


def test_callback_state_for_other_user_403(client_for, make_user, make_org):
    a, b = make_user(), make_user()
    org = make_org(a)
    st = _state(client_for(a), org.id)
    r = client_for(b).get("/github/install/callback", params={"installation_id": 1, "state": st})
    assert r.status_code == 403


def test_callback_user_no_longer_owner_403(db, client_for, make_user, make_org, add_member):
    a, b = make_user(), make_user()
    org = make_org(a)
    add_member(org, b, Role.owner)
    cb = client_for(b)
    st = _state(cb, org.id)
    # b is demoted between redirect and callback
    from app.models import Membership

    m = db.scalar(select(Membership).where(Membership.user_id == b.id))
    m.role = Role.member
    db.commit()
    r = cb.get("/github/install/callback", params={"installation_id": 1, "state": st})
    assert r.status_code == 403
    assert db.scalar(select(Integration)) is None


def test_callback_installation_bound_to_other_org_409(db, client_for, make_user, make_org):
    a, b = make_user(), make_user()
    oa, ob = make_org(a), make_org(b)
    ca, cb = client_for(a), client_for(b)
    ra = ca.get(
        "/github/install/callback", params={"installation_id": 7, "state": _state(ca, oa.id)}
    )
    assert ra.status_code == 302
    rb = cb.get(
        "/github/install/callback", params={"installation_id": 7, "state": _state(cb, ob.id)}
    )
    assert rb.status_code == 409
    db.expire_all()
    assert db.scalar(select(Integration).where(Integration.org_id == ob.id)) is None
    assert db.scalar(select(Integration).where(Integration.org_id == oa.id)) is not None
