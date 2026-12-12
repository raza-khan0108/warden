# Warden — AI Software Engineering Command Center

Warden indexes GitHub repos, answers architecture questions with citations,
reviews PRs, and takes approved actions through an MCP gateway. See
`docs/architecture.md` for the full spec and `docs/v1-scope.md` for what's
in/out of V1.

## Tech stack
- Backend: Python, FastAPI, SQLAlchemy, Alembic, Celery
- DB: PostgreSQL + pgvector, Redis
- Frontend: Next.js, TypeScript, Tailwind, shadcn/ui
- Agents: LangGraph
- Infra: Docker Compose (local), AWS later (free-tier path TBD — Postgres +
  Redis + Celery together won't comfortably fit free tier; decide RDS+EC2
  vs. moving workers to Lambda when we get there, not now)

## Repo layout
```
backend/app/{api,services,models,workers,agents,mcp,evals}/
backend/alembic/versions/
backend/tests/
frontend/app/
frontend/theme/tokens.css
docs/
.claude/agents/
```

## Website theme — "Warden Cream"
Two-tone: cream (`#EEEADD`) light surfaces, near-black (`#1C1B18`) dark
surfaces, single orange accent (`#E8622E`) for CTAs/active states/badges.
Heavy rounding (20-24px cards, full-pill buttons/tabs), no shadows, bold
sans headings. Exact tokens: `frontend/theme/tokens.css`.

Reuse patterns directly:
- segmented control → view switcher (Code / Diagram / Chat)
- dark header + date badge → repo header + branch/PR-count badge
- colored avatar chip + status pill → reviewer chip + approval status
  (pending/approved) — matches the `approvals` table states 1:1
- list row with left accent block → PR finding row, accent = severity
- calendar grid cell style → commit/activity heatmap cell style

`frontend-agent` must apply these tokens to every new page. It should not
invent its own palette or fall back to shadcn defaults when a token exists.

## Commands
- `make dev` — docker compose up (backend + frontend + db + redis)
- `make test` — backend pytest + frontend test
- `make migrate` — alembic upgrade head
- `make lint` — ruff + eslint

## Operating mode: match plan depth to task size

Before acting, classify the request and state which mode you picked in
one line before doing the work.

**Quick mode** — typo fixes, one-line config changes, a log line, small
copy edits. No plan needed. Just do it and summarize the diff.

**Standard mode** — a single function/endpoint/component, a bugfix with
a known cause, a small migration. Write a short plan (3-6 steps), confirm
it makes sense, then implement.

**Plan mode (extended)** — anything touching the data model, the MCP
gateway/policy engine, cross-cutting auth/tenancy changes, or anything
spanning more than ~3 files. Enter plan mode explicitly, produce a
numbered plan referencing exact files, and wait for approval before
writing code.

**Delegate mode** — the task decomposes into independent pieces (e.g.
"ingest issues AND build the PR diff viewer AND write migrations").
Break it into subagent tasks per the table below and run them with the
Task tool, not sequentially in the main thread.

Rule of thumb: if unsure, prefer the heavier mode — confirming a plan is
cheap, redoing a wrong data-model change is not.

## Subagents
Defined under `.claude/agents/`. Each has its own context and a narrow
toolset; the main thread orchestrates and doesn't do their work itself.

| Subagent | Scope | Trigger words |
|---|---|---|
| `ingestion-agent` | Repo cloning, chunking, embeddings, Celery jobs | index, chunk, embed, ingest |
| `api-agent` | FastAPI routes, schemas, DB models, migrations | endpoint, migration, model, schema |
| `mcp-gateway-agent` | MCP tool registration, policy engine, approvals | MCP, tool policy, approval, gateway |
| `pr-review-agent` | LangGraph PR review / issue-summary agent logic | review agent, PR analysis, duplicate detection |
| `frontend-agent` | Next.js pages/components, theme application | page, component, UI, dashboard |
| `test-agent` | Writes/updates tests for whatever another agent changed | runs after any other agent finishes |
| `eval-agent` | Maintains the eval set, runs retrieval/faithfulness checks | eval, retrieval quality, faithfulness |

Orchestration rule: main thread picks the mode above, then either does
the work directly (quick/standard) or dispatches to subagent(s)
(plan/delegate), then always routes through `test-agent` before marking
a change done.

## Non-negotiables
- Every DB query filters by `org_id`. No exceptions.
- No subagent calls a GitHub *write* MCP tool directly — it creates a row
  in `tool_calls` and stops; approval is a separate, explicit step.
- No subagent runs `git push`, merges, or touches CI secrets.
- New endpoints need a migration (if schema changed) + a test, in the
  same task, before being marked complete.
