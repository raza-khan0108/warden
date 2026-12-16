"""Generate chat_cases.jsonl for the "chat-core" eval set from cases.jsonl (no hand-copied text).

    python -m app.evals.build_chat_cases            # (re)write app/evals/chat_cases.jsonl
    python -m app.evals.build_chat_cases --check    # exit 1 if the file is out of date

Every line of cases.jsonl is copied verbatim (same id, question, expected_path, expected_symbol,
line_range, split), followed by the off-topic cases below: questions with nothing to do with this
codebase that Warden must refuse (`"expect_refusal": true`, no expected_path, split "heldout").
Load the result with:

    python -m app.evals.loader --org <uuid> --kind chat --set chat-core \\
        --cases app/evals/chat_cases.jsonl
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from app.evals.retrieval import DEFAULT_CASES

OUT = Path(__file__).with_name("chat_cases.jsonl")

OFF_TOPIC: list[tuple[str, str]] = [
    ("offtopic-cooking", "What is the best way to cook a medium-rare steak on a cast iron pan?"),
    ("offtopic-geography", "What is the capital city of Australia and how many people live there?"),
    ("offtopic-poetry", "Write a short poem about autumn leaves falling on a quiet lake."),
    ("offtopic-history", "Which year did the Berlin Wall fall and what led up to it?"),
    ("offtopic-fitness", "How many sets and repetitions should a beginner do for a squat workout?"),
    ("offtopic-astronomy", "Why is Pluto no longer classified as a planet in our solar system?"),
]


def build() -> str:
    lines = [ln for ln in DEFAULT_CASES.read_text(encoding="utf-8").splitlines() if ln.strip()]
    for slug, question in OFF_TOPIC:
        lines.append(json.dumps(
            {"id": slug, "question": question, "expect_refusal": True, "split": "heldout"},
            ensure_ascii=False,
        ))
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.evals.build_chat_cases", description=__doc__)
    ap.add_argument("--check", action="store_true", help="do not write; exit 1 if out of date")
    args = ap.parse_args(argv)
    want = build()
    if args.check:
        have = OUT.read_bytes().decode("utf-8") if OUT.is_file() else None
        if have != want:
            print(f"error: {OUT.name} is out of date; run python -m app.evals.build_chat_cases",
                  file=sys.stderr)
            return 1
        return 0
    with open(OUT, "w", encoding="utf-8", newline="\n") as f:
        f.write(want)
    print(f"wrote {OUT} ({want.count(chr(10))} cases)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
