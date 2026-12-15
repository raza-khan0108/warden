"""Concurrency: two owners demoting/removing each other must never leave an org ownerless."""
import threading

from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import Membership, Role
from app.services import orgs as org_service


def _run_pair(fn_a, fn_b):
    """Run two callables on separate sessions, released together by a barrier."""
    barrier = threading.Barrier(2)
    results: list = [None, None]

    def worker(i, fn):
        s = SessionLocal()
        try:
            barrier.wait(timeout=10)
            fn(s)
            results[i] = "ok"
        except org_service.OrgError as e:
            results[i] = e.status_code
        finally:
            s.close()

    threads = [threading.Thread(target=worker, args=(i, f)) for i, f in enumerate((fn_a, fn_b))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    return results


def _owner_count(db, org_id):
    db.expire_all()
    return db.scalar(
        select(func.count()).select_from(Membership).where(
            Membership.org_id == org_id, Membership.role == Role.owner
        )
    )


def test_concurrent_mutual_demotion_keeps_one_owner(db, make_user, make_org, add_member):
    a, b = make_user("a"), make_user("b")
    org = make_org(a)
    add_member(org, b, Role.owner)
    org_id, a_id, b_id = org.id, a.id, b.id  # plain ids: ORM objects aren't thread-safe

    for _ in range(5):  # repeat to give a missing lock a chance to show up
        results = _run_pair(
            lambda s: org_service.update_member_role(s, org_id, b_id, Role.member),
            lambda s: org_service.update_member_role(s, org_id, a_id, Role.member),
        )
        assert sorted(map(str, results)) == ["409", "ok"], results
        assert _owner_count(db, org_id) == 1
        # reset to two owners for the next round
        db.execute(
            Membership.__table__.update()
            .where(Membership.org_id == org_id)
            .values(role=Role.owner)
        )
        db.commit()


def test_concurrent_mutual_removal_keeps_one_owner(db, make_user, make_org, add_member):
    a, b = make_user("a"), make_user("b")
    org = make_org(a)
    add_member(org, b, Role.owner)
    org_id, a_id, b_id = org.id, a.id, b.id

    results = _run_pair(
        lambda s: org_service.remove_member(s, org_id, b_id),
        lambda s: org_service.remove_member(s, org_id, a_id),
    )
    assert sorted(map(str, results)) == ["409", "ok"], results
    assert _owner_count(db, org_id) == 1
