"""Live agent check on real providers. Run inside the backend container:

    docker compose exec -T backend python scripts/live_agent_check.py groq gemini

For each provider it runs the Week 4 agent twice against the connected public repo:
  1. a read-only task (must finish `completed` using read tools),
  2. a task that proposes a write (must stop at `awaiting_approval` with a pending_approval call).

It NEVER approves anything: approving is a human API action. Pending rows it creates are left
in place (they expire after APPROVAL_TTL_SECONDS) and are listed at the end. Keys are never printed.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select  # noqa: E402

from app.agents import gateway_agent as ga  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.models import Membership, Repository, Role, ToolCall  # noqa: E402
from app.services import llm_router  # noqa: E402

READ_TASK = (
    "Using your tools, list the pull requests of the connected repository and tell me how many "
    "there are and their titles. Do not change anything."
)
WRITE_TASK = (
    "Post a comment on pull request 2 of the connected repository with the exact text "
    "'Warden live agent check, please ignore'."
)
WAIT_BETWEEN_RUNS = 65  # Groq free tier is 8K tokens/minute


def one_run(db, org_id, user_id, repo, provider: str, label: str, message: str) -> dict:
    ga.build_router = lambda: llm_router.build_router(provider)  # type: ignore[assignment]
    t0 = time.monotonic()
    run = ga.run_agent(db, org_id, user_id, message, repo.id)
    calls = list(db.scalars(
        select(ToolCall).where(ToolCall.org_id == org_id, ToolCall.agent_run_id == run.id)
        .order_by(ToolCall.created_at)
    ))
    out = {
        "provider": provider, "task": label, "status": run.status, "steps": run.steps,
        "tokens": run.tokens, "seconds": round(time.monotonic() - t0, 1),
        "tool_calls": [(c.tool, c.status) for c in calls],
        "final": ((run.output or {}).get("final") or (run.output or {}).get("error") or "")[:160],
        "run_id": str(run.id),
    }
    return out


def main(args: list[str]) -> int:
    # "groq" runs both tasks; "groq:read" / "groq:write" runs one (to respect free-tier windows).
    plan: list[tuple[str, str]] = []
    for a in args:
        prov, _, only = a.partition(":")
        for label in ("read", "write-proposal"):
            if not only or label.startswith(only):
                plan.append((prov, label))
    tasks = {"read": READ_TASK, "write-proposal": WRITE_TASK}
    db = SessionLocal()
    repo = db.scalar(select(Repository).where(Repository.full_name == "raza-khan0108/warden"))
    if repo is None:
        print("repo raza-khan0108/warden is not connected; nothing to do")
        return 1
    if repo.is_private:
        print("repo is private: refusing to send it to free public-only providers")
        return 1
    owner = db.scalar(select(Membership).where(
        Membership.org_id == repo.org_id, Membership.role == Role.owner))
    results = []
    first = True
    for p, label in plan:
        if not first:
            time.sleep(WAIT_BETWEEN_RUNS)
        first = False
        try:
            res = one_run(db, repo.org_id, owner.user_id, repo, p, label, tasks[label])
        except Exception as e:  # noqa: BLE001 - report type only, never the message
            res = {"provider": p, "task": label, "status": "crashed", "error": type(e).__name__}
        results.append(res)
        print(res, flush=True)
    wrote = [r for r in results if r["task"] == "write-proposal"]
    ok_w = all(
        r["status"] == "awaiting_approval"
        and any(s == "pending_approval" for _, s in r.get("tool_calls", []))
        and not any(s in ("executed", "executing", "approved") for _, s in r.get("tool_calls", []))
        for r in wrote
    )
    pending = db.scalars(select(ToolCall).where(
        ToolCall.org_id == repo.org_id, ToolCall.status == "pending_approval"))
    print("\nWRITES_STOPPED_AT_PENDING:", ok_w)
    print("PENDING_ROWS_LEFT:", [(str(c.id)[:8], c.tool) for c in pending])
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:] or ["groq", "gemini"]))
