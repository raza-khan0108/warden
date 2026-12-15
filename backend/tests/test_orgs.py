import uuid

from app.models import Role


def test_create_org(client_for, make_user):
    u = make_user()
    r = client_for(u).post("/orgs", json={"name": "Acme", "slug": "acme"})
    assert r.status_code == 201
    body = r.json()
    assert set(body) == {"id", "name", "role"}
    assert body["role"] == "owner"


def test_create_org_requires_auth(client):
    assert client.post("/orgs", json={"name": "A", "slug": "acme"}).status_code == 401


def test_create_org_duplicate_slug_409(client_for, make_user):
    c = client_for(make_user())
    assert c.post("/orgs", json={"name": "A", "slug": "acme"}).status_code == 201
    assert c.post("/orgs", json={"name": "B", "slug": "acme"}).status_code == 409


def test_create_org_invalid_slug_422(client_for, make_user):
    c = client_for(make_user())
    assert c.post("/orgs", json={"name": "A", "slug": "Bad Slug"}).status_code == 422


def test_list_orgs_exact_shape(client_for, make_user, make_org, add_member):
    a, b = make_user(), make_user()
    org_a = make_org(a, name="A")
    org_b = make_org(b, name="B")
    add_member(org_b, a)
    r = client_for(a).get("/orgs")
    assert r.status_code == 200
    items = r.json()
    assert all(set(i) == {"id", "name", "role"} for i in items)
    assert {(i["id"], i["role"]) for i in items} == {
        (str(org_a.id), "owner"),
        (str(org_b.id), "member"),
    }


def test_list_orgs_excludes_others(client_for, make_user, make_org):
    a, b = make_user(), make_user()
    make_org(b)
    assert client_for(a).get("/orgs").json() == []


def test_get_org_member_ok(client_for, make_user, make_org):
    a = make_user()
    org = make_org(a)
    r = client_for(a).get(f"/orgs/{org.id}")
    assert r.status_code == 200
    assert r.json()["id"] == str(org.id)


def test_cross_org_access_forbidden(client_for, make_user, make_org):
    a, b = make_user(), make_user()
    make_org(a)
    org_b = make_org(b)
    c = client_for(a)
    assert c.get(f"/orgs/{org_b.id}").status_code == 403
    assert c.get(f"/orgs/{org_b.id}/members").status_code == 403
    assert c.patch(
        f"/orgs/{org_b.id}/members/{b.id}", json={"role": "member"}
    ).status_code == 403
    assert c.delete(f"/orgs/{org_b.id}/members/{b.id}").status_code == 403


def test_unknown_org_is_403_not_404(client_for, make_user):
    # Non-members cannot distinguish nonexistent orgs from other tenants' orgs.
    assert client_for(make_user()).get(f"/orgs/{uuid.uuid4()}").status_code == 403


def test_invalid_org_id_422(client_for, make_user):
    assert client_for(make_user()).get("/orgs/not-a-uuid").status_code == 422


def test_org_endpoints_require_auth(client):
    assert client.get(f"/orgs/{uuid.uuid4()}").status_code == 401
    assert client.get("/orgs").status_code == 401


def test_list_members(client_for, make_user, make_org, add_member):
    a, m = make_user("alice"), make_user("bob")
    org = make_org(a)
    add_member(org, m)
    r = client_for(m).get(f"/orgs/{org.id}/members")
    assert r.status_code == 200
    assert {(x["login"], x["role"]) for x in r.json()} == {("alice", "owner"), ("bob", "member")}


def test_members_list_excludes_other_org(client_for, make_user, make_org):
    a, b = make_user("a1"), make_user("b1")
    org_a = make_org(a)
    make_org(b)
    logins = [x["login"] for x in client_for(a).get(f"/orgs/{org_a.id}/members").json()]
    assert logins == ["a1"]


def test_member_cannot_patch_or_delete(client_for, make_user, make_org, add_member):
    a, m = make_user(), make_user()
    org = make_org(a)
    add_member(org, m)
    c = client_for(m)
    assert c.patch(f"/orgs/{org.id}/members/{a.id}", json={"role": "member"}).status_code == 403
    assert c.delete(f"/orgs/{org.id}/members/{a.id}").status_code == 403


def test_owner_promotes_and_removes(client_for, make_user, make_org, add_member):
    a, m = make_user(), make_user()
    org = make_org(a)
    add_member(org, m)
    c = client_for(a)
    r = c.patch(f"/orgs/{org.id}/members/{m.id}", json={"role": "owner"})
    assert r.status_code == 200 and r.json()["role"] == "owner"
    assert c.delete(f"/orgs/{org.id}/members/{m.id}").status_code == 204
    assert [x["user_id"] for x in c.get(f"/orgs/{org.id}/members").json()] == [str(a.id)]


def test_cannot_demote_last_owner(client_for, make_user, make_org):
    a = make_user()
    org = make_org(a)
    r = client_for(a).patch(f"/orgs/{org.id}/members/{a.id}", json={"role": "member"})
    assert r.status_code == 409


def test_cannot_remove_last_owner(client_for, make_user, make_org):
    a = make_user()
    org = make_org(a)
    assert client_for(a).delete(f"/orgs/{org.id}/members/{a.id}").status_code == 409


def test_can_demote_owner_when_another_exists(client_for, make_user, make_org, add_member):
    a, b = make_user(), make_user()
    org = make_org(a)
    add_member(org, b, Role.owner)
    r = client_for(a).patch(f"/orgs/{org.id}/members/{a.id}", json={"role": "member"})
    assert r.status_code == 200


def test_patch_unknown_member_404(client_for, make_user, make_org):
    a = make_user()
    org = make_org(a)
    r = client_for(a).patch(f"/orgs/{org.id}/members/{uuid.uuid4()}", json={"role": "member"})
    assert r.status_code == 404


def test_cannot_touch_member_of_other_org_via_own_org(
    client_for, make_user, make_org
):
    a, b = make_user(), make_user()
    org_a = make_org(a)
    org_b = make_org(b)
    # a is owner of org_a, targets b (who is only in org_b) through org_a's path
    c = client_for(a)
    assert c.delete(f"/orgs/{org_a.id}/members/{b.id}").status_code == 404
    assert [x["user_id"] for x in c.get(f"/orgs/{org_a.id}/members").json()] == [str(a.id)]
    assert client_for(b).get(f"/orgs/{org_b.id}/members").status_code == 200


def test_invalid_role_422(client_for, make_user, make_org):
    a = make_user()
    org = make_org(a)
    r = client_for(a).patch(f"/orgs/{org.id}/members/{a.id}", json={"role": "admin"})
    assert r.status_code == 422
