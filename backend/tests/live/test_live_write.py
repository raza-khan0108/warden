"""LIVE GitHub write test. Skipped unless explicitly enabled; never run by default or in CI.

Enable locally ONLY with a throwaway repo you own and a configured GitHub App:
    WARDEN_LIVE_WRITE=1 WARDEN_LIVE_REPO=owner/name ENV=dev pytest tests/live -q
The default suite forces ENV=test (conftest), where the writer is the in-memory fake, so this
test additionally refuses to run when ENV=test. CI never sets WARDEN_LIVE_WRITE.
"""
import os

import pytest

LIVE = os.environ.get("WARDEN_LIVE_WRITE") == "1" and bool(os.environ.get("WARDEN_LIVE_REPO"))

pytestmark = pytest.mark.skipif(
    not LIVE, reason="live GitHub write test: set WARDEN_LIVE_WRITE=1 and WARDEN_LIVE_REPO"
)


def test_live_create_issue_after_approval():
    from app.config import get_settings

    if get_settings().env == "test":
        pytest.skip("conftest forces ENV=test (fake writer); run with a non-test ENV config")
    pytest.skip("skeleton: wire a real org/installation, request create_issue, approve, verify, "
                "then close the issue. Intentionally unimplemented until the owner approves.")
