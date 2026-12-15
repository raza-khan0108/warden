"""Boot-time safety: the fake GitHub writer / fake token / fake client must be impossible to
reach in production.

`fakes_allowed()` is the ONE predicate every fake factory consults. It is true only when
ENV=test AND WARDEN_ALLOW_FAKE_WRITES=1 AND the database name ends in `_test`.
`assert_boot_safe()` refuses to start the API or a Celery worker in any other combination
that looks like a half-configured test or a production box with the fake flag set.
"""
from __future__ import annotations

from app.config import Settings, get_settings


def _db_name(database_url: str) -> str:
    return (database_url or "").rsplit("/", 1)[-1].split("?")[0]


def fakes_allowed(settings: Settings | None = None) -> bool:
    s = settings or get_settings()
    return (
        s.env == "test"
        and s.allow_fake_writes == "1"
        and _db_name(s.database_url).endswith("_test")
    )


def assert_boot_safe(settings: Settings | None = None) -> None:
    s = settings or get_settings()
    if s.env == "test":
        if s.allow_fake_writes != "1":
            raise RuntimeError(
                "Refusing to boot: ENV=test requires WARDEN_ALLOW_FAKE_WRITES=1 (test suite only)."
            )
        if not _db_name(s.database_url).endswith("_test"):
            raise RuntimeError(
                "Refusing to boot: ENV=test requires a database whose name ends with _test."
            )
        return
    if s.allow_fake_writes:
        raise RuntimeError(
            "Refusing to boot: WARDEN_ALLOW_FAKE_WRITES is set but ENV is not 'test'. "
            "Fake GitHub writes must never be enabled outside the test suite."
        )
