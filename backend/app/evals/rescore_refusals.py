"""Re-score refusal flags of a stored chat eval run from saved answer excerpts (no LLM calls).

    python -m app.evals.rescore_refusals --org <uuid> --run <uuid> [--apply]

Dry-run by default. Only judge.chat.refused / refusal_correct and eval_runs.summary change.
"""

from __future__ import annotations

import argparse
import sys
import uuid

from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from app.evals.chat_runner import _stored_rows, is_refusal, summarize_chat
from app.models import EvalCase, EvalResult, EvalRun


def rescore(db, org_id: uuid.UUID, run_id: uuid.UUID, *, apply: bool) -> dict:
    run = db.scalar(select(EvalRun).where(EvalRun.id == run_id, EvalRun.org_id == org_id))
    if run is None:
        raise SystemExit("run not found in this org")
    results = db.execute(
        select(EvalResult, EvalCase.slug)
        .join(EvalCase, (EvalCase.id == EvalResult.eval_case_id)
              & (EvalCase.org_id == EvalResult.org_id))
        .where(EvalResult.org_id == org_id, EvalResult.eval_run_id == run_id)
    ).all()
    changed = []
    for res, slug in results:
        chat = (res.judge or {}).get("chat")
        if not chat or res.error or chat.get("weak") or not res.answer_excerpt:
            continue
        new = is_refusal(res.answer_excerpt, int(chat.get("citations_valid") or 0))
        if new != chat.get("refused"):
            changed.append({"case": slug, "was": chat.get("refused"), "now": new})
            if apply:
                chat["refused"] = new
                chat["refusal_correct"] = new == bool(chat.get("expect_refusal"))
                flag_modified(res, "judge")
    if apply:
        db.flush()
        rows = _stored_rows(db, org_id, run_id)
        old = run.summary or {}
        run.summary = summarize_chat(
            rows, k=old.get("k", 5), split=old.get("split") or "all",
            partial=bool(old.get("partial")),
        )
        flag_modified(run, "summary")
        db.commit()
    return {"changed": changed, "applied": apply}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.evals.rescore_refusals", description=__doc__)
    ap.add_argument("--org", required=True, type=uuid.UUID)
    ap.add_argument("--run", required=True, type=uuid.UUID)
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    from app.db import SessionLocal

    with SessionLocal() as db:
        out = rescore(db, a.org, a.run, apply=a.apply)
    for c in out["changed"]:
        print(f"{c['case']}: refused {c['was']} -> {c['now']}")
    print(f"{len(out['changed'])} changed ({'applied' if a.apply else 'dry-run'})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
