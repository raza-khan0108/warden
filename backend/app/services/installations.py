"""GitHub App installation lifecycle: keep `repositories.access_status` in step with GitHub.

access_status: active (covered by a live installation) | removed (dropped from the installation)
| suspended (installation suspended) | revoked (installation deleted). Documents/chunks are always
kept. Every repository/integration query is scoped by org_id. The only global lookup is the
installation_id -> integration resolution, because a verified webhook carries just GitHub's
installation id; after that, everything uses that integration's own org_id. All functions are
idempotent and never write to GitHub.
"""
from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.models import Integration, Repository
from app.services.github_app import GitHubClient, GitHubError, get_github_client

log = logging.getLogger(__name__)


def integration_for_installation(db: Session, installation_id: int) -> Integration | None:
    # Documented global lookup: installation_id is globally unique (see Integration model).
    return db.scalar(select(Integration).where(Integration.installation_id == installation_id))


def _set_access(db: Session, org_id, status: str, only_from: tuple[str, ...] | None = None) -> int:
    stmt = update(Repository).where(Repository.org_id == org_id)
    if only_from is not None:
        stmt = stmt.where(Repository.access_status.in_(only_from))
    stmt = stmt.where(Repository.access_status != status).values(access_status=status)
    return db.execute(stmt).rowcount or 0


def reconcile(db: Session, integration: Integration, client: GitHubClient | None = None
              ) -> dict[str, int]:
    """Compare the installation's current repos with this org's repos.

    Repos no longer covered become `removed`; covered ones come back to `active` (unless the
    installation itself is suspended). Name, branch and privacy are refreshed from GitHub.
    Raises GitHubError if GitHub cannot be listed (nothing is changed in that case).
    """
    org_id = integration.org_id
    client = client or get_github_client(int(integration.installation_id))
    covered = {int(r["id"]): r for r in client.list_installation_repos()}
    suspended = integration.suspended_at is not None
    removed = reactivated = 0
    for repo in db.scalars(select(Repository).where(Repository.org_id == org_id)):
        info = covered.get(repo.github_repo_id)
        if info is None:
            if repo.access_status != "removed":
                repo.access_status = "removed"
                removed += 1
            continue
        want = "suspended" if suspended else "active"
        if repo.access_status != want:
            repo.access_status = want
            reactivated += 1
        if info.get("full_name"):
            repo.full_name = info["full_name"]
        if "private" in info:
            repo.github_private = bool(info["private"])
            if repo.github_private:
                repo.is_private = True  # fail closed; never flips public automatically
    db.commit()
    return {"removed": removed, "reactivated": reactivated}


def suspend(db: Session, installation_id: int) -> bool:
    integ = integration_for_installation(db, installation_id)
    if integ is None:
        return False
    if integ.suspended_at is None:
        integ.suspended_at = datetime.now(UTC)
    _set_access(db, integ.org_id, "suspended", only_from=("active",))
    db.commit()
    return True


def unsuspend(db: Session, installation_id: int, client: GitHubClient | None = None) -> bool:
    integ = integration_for_installation(db, installation_id)
    if integ is None:
        return False
    integ.suspended_at = None
    _set_access(db, integ.org_id, "active", only_from=("suspended",))
    db.commit()
    try:  # coverage may have changed while suspended
        reconcile(db, integ, client)
    except GitHubError:
        log.warning("reconcile after unsuspend failed for installation %s", installation_id)
    return True


def deleted(db: Session, installation_id: int) -> bool:
    """Installation uninstalled: repos become `revoked` (documents kept); integration removed."""
    integ = integration_for_installation(db, installation_id)
    if integ is None:
        return False
    _set_access(db, integ.org_id, "revoked")
    db.execute(
        delete(Integration).where(
            Integration.id == integ.id, Integration.org_id == integ.org_id
        )
    )
    db.commit()
    return True


def repository_event(db: Session, installation_id: int | None, action: str,
                     repo_payload: dict[str, Any]) -> bool:
    """`repository` event: rename/transfer -> new full_name, privatized/publicized -> flag,
    deleted -> removed. Scoped to the org that owns the event's installation (if given)."""
    github_repo_id = int(repo_payload["id"])
    integ = integration_for_installation(db, installation_id) if installation_id else None
    stmt = select(Repository).where(Repository.github_repo_id == github_repo_id)
    if integ is not None:
        stmt = stmt.where(Repository.org_id == integ.org_id)
    # Without an installation the same GitHub repo may be connected in several orgs; each row
    # is updated using its own org_id below.
    repos = list(db.scalars(stmt))
    for repo in repos:
        if action == "deleted":
            repo.access_status = "removed"
            continue
        if repo_payload.get("full_name"):
            repo.full_name = repo_payload["full_name"]
        if "private" in repo_payload:
            repo.github_private = bool(repo_payload["private"])
            if repo.github_private:
                repo.is_private = True
    db.commit()
    return bool(repos)
