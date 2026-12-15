from app.models import Integration, Role
from app.services import tenancy


def test_membership_scoped_to_org(db, make_user, make_org):
    a, b = make_user(), make_user()
    org_a, org_b = make_org(a), make_org(b)
    assert tenancy.get_membership(db, a.id, org_a.id).role == Role.owner
    assert tenancy.get_membership(db, a.id, org_b.id) is None
    assert tenancy.is_owner(db, a.id, org_a.id)
    assert not tenancy.is_owner(db, a.id, org_b.id)


def test_list_user_orgs_only_own(db, make_user, make_org):
    a, b = make_user(), make_user()
    org_a = make_org(a)
    make_org(b)
    assert [o.id for o in tenancy.list_user_orgs(db, a.id)] == [org_a.id]


def test_list_org_members_scoped(db, make_user, make_org, add_member):
    a, b, c = make_user(), make_user(), make_user()
    org_a, org_b = make_org(a), make_org(b)
    add_member(org_a, c)
    assert {m.user_id for m in tenancy.list_org_members(db, org_a.id)} == {a.id, c.id}
    assert {m.user_id for m in tenancy.list_org_members(db, org_b.id)} == {b.id}


def test_get_integration_scoped(db, make_user, make_org):
    a, b = make_user(), make_user()
    org_a, org_b = make_org(a), make_org(b)
    db.add(Integration(org_id=org_a.id, type="github", installation_id=42))
    db.commit()
    assert tenancy.get_integration(db, org_a.id, "github").installation_id == 42
    assert tenancy.get_integration(db, org_b.id, "github") is None
    assert tenancy.get_integration(db, org_a.id, "slack") is None
