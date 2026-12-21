"""Connect a public GitHub repository by pasting its link (no GitHub App installation needed).

Safety rules: the user's string is only ever PARSED into (owner, name); the only thing ever
requested is `/repos/{owner}/{name}` built from those validated parts. Private and missing
repositories are indistinguishable to the caller. The repo is stored with source='public_url'
(read-only: never a target of write tools, no webhooks). Every query filters on org_id.
"""
from __future__ import annotations

import logging
import re
import threading
import uuid
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import IngestionJob, Membership, Repository, Role
from app.services.github_app import GitHubError, get_public_client
from app.services.llm_limits import FailOpenCounters, MemoryCounters, RedisCounters
from app.services.repos import RepoError, enqueue

log = logging.getLogger(__name__)

INVALID_URL = (
    "Enter a public GitHub repository link, like https://github.com/owner/name or owner/name."
)
PUBLIC_ONLY = "Only public GitHub repositories can be added by link."

_OWNER = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
_NAME = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_HOSTS = {"github.com", "www.github.com"}
_MAX_LEN = 300


def parse_github_url(raw: str) -> tuple[str, str]:
    """Strictly parse a GitHub repo reference into (owner, name). Raises ValueError(INVALID_URL).

    Accepted: https://[www.]github.com/owner/name[.git][/][/tree/...][?query][#fragment] and
    bare owner/name[.git]. Everything else (other hosts/schemes, userinfo, ports, percent
    escapes, backslashes, whitespace/control characters) is rejected.
    """
    if not isinstance(raw, str):
        raise ValueError(INVALID_URL)
    s = raw.strip()
    if not s or len(s) > _MAX_LEN or any(ord(c) <= 0x20 or ord(c) >= 0x7F for c in s):
        raise ValueError(INVALID_URL)
    if "\\" in s or "%" in s or "@" in s:
        raise ValueError(INVALID_URL)

    if "://" in s:
        try:
            parts = urlsplit(s)
            port = parts.port
        except ValueError:
            raise ValueError(INVALID_URL) from None
        if parts.scheme != "https" or port is not None:
            raise ValueError(INVALID_URL)
        if parts.username is not None or parts.password is not None:
            raise ValueError(INVALID_URL)
        if parts.netloc.lower() not in _HOSTS:  # exact host: no userinfo, port or subdomain
            raise ValueError(INVALID_URL)
        path = parts.path
        if not path.startswith("/"):
            raise ValueError(INVALID_URL)
        segs = path[1:].split("/")
    else:
        if "?" in s or "#" in s or ":" in s:
            raise ValueError(INVALID_URL)
        segs = s.split("/")

    if len(segs) < 2:
        raise ValueError(INVALID_URL)
    owner, name, rest = segs[0], segs[1], segs[2:]
    if rest:
        trailing_slash = rest == [""]
        tree = len(rest) >= 2 and rest[0] == "tree" and all(rest[1:])
        # bare "owner/name/tree/x" is allowed too; anything else is not a repo reference
        if not (trailing_slash or tree):
            raise ValueError(INVALID_URL)
    name = name.removesuffix(".git")
    if not _OWNER.fullmatch(owner) or not _NAME.fullmatch(name) or name in (".", ".."):
        raise ValueError(INVALID_URL)
    return owner, name


# ------------------------------------------------------------------ rate limit

_counters = None
_counters_lock = threading.Lock()


def _get_counters():
    global _counters
    with _counters_lock:
        if _counters is None:
            s = get_settings()
            if s.env == "test":
                _counters = MemoryCounters()
            else:
                _counters = FailOpenCounters(RedisCounters(s.redis_url))
        return _counters


def reset_rate_limit() -> None:
    global _counters
    with _counters_lock:
        _counters = None


def check_rate_limit(user_id: uuid.UUID) -> None:
    s = get_settings()
    if s.from_url_rate_limit <= 0:
        return
    n = _get_counters().incr(f"from-url:{user_id}", s.from_url_rate_window_seconds)
    if n > s.from_url_rate_limit:
        raise RepoError(429, "Too many repositories added recently; try again later.")


# --------------------------------------------------------------------- the flow

def public_repo_count(db: Session, user_id: uuid.UUID) -> int:
    """Public-link repos in the workspaces this user owns (joined on org_id)."""
    return db.scalar(
        select(func.count(Repository.id))
        .select_from(Repository)
        .join(
            Membership,
            (Membership.org_id == Repository.org_id)
            & (Membership.user_id == user_id)
            & (Membership.role == Role.owner),
        )
        .where(Repository.source == "public_url")
    ) or 0


def add_public_repo(
    db: Session, org_id: uuid.UUID, user_id: uuid.UUID, url: str
) -> tuple[Repository, IngestionJob]:
    try:
        owner, name = parse_github_url(url)
    except ValueError as e:
        raise RepoError(422, str(e)) from None
    check_rate_limit(user_id)
    cap = get_settings().max_public_repos_per_user
    if cap >= 0 and public_repo_count(db, user_id) >= cap:
        raise RepoError(
            429, f"You can add up to {cap} repositories by link. Remove one to add another."
        )

    try:
        data = get_public_client().get_repo(f"{owner}/{name}")
    except GitHubError as e:
        if e.status in (403, 429) and "rate limit" in str(e).lower():
            raise RepoError(503, "GitHub is busy; try again in a few minutes.") from None
        if e.status in (404, 403, 451, 401):
            raise RepoError(422, PUBLIC_ONLY) from None
        log.warning("public repo lookup failed: %s", e)
        raise RepoError(502, "Could not reach GitHub; try again shortly.") from None
    except Exception as e:  # noqa: BLE001
        log.warning("public repo lookup failed: %s", type(e).__name__)
        raise RepoError(502, "Could not reach GitHub; try again shortly.") from None

    if not isinstance(data, dict):
        raise RepoError(422, PUBLIC_ONLY)
    full_name = data.get("full_name")
    repo_id = data.get("id")
    if data.get("private") is not False or not isinstance(repo_id, int):
        raise RepoError(422, PUBLIC_ONLY)  # private (or malformed): same answer as missing
    o, _, n = (full_name or "").partition("/")
    if not (_OWNER.fullmatch(o) and _NAME.fullmatch(n)):
        raise RepoError(422, PUBLIC_ONLY)

    exists = db.scalar(
        select(Repository.id).where(
            Repository.org_id == org_id, Repository.github_repo_id == repo_id
        )
    )
    if exists is not None:
        raise RepoError(409, "Repository is already connected")
    repo = Repository(
        org_id=org_id, github_repo_id=repo_id, full_name=full_name,
        default_branch=str(data.get("default_branch") or "main"),
        is_private=False, github_private=False, source="public_url",
    )
    db.add(repo)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise RepoError(409, "Repository is already connected") from None
    return repo, enqueue(db, org_id, repo.id, "full")
