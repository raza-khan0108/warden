# Warden

AI software engineering command center: indexes GitHub repos, answers architecture
questions with citations, reviews PRs, and takes approved actions through an MCP gateway.

**Resuming work? Read `docs/progress.md` first.** Status: Week 1 and the UI refresh are done;
Week 2 (ingestion) is next.

## Quick start
```
cp .env.example .env     # fill in GitHub App values; see docs/github-app-setup.md
docker compose up -d     # db, redis, backend, worker, frontend
make migrate             # alembic upgrade head
```
Frontend: http://localhost:3000 · API: http://localhost:8000 (`/docs` for OpenAPI).

## Docs
- `CLAUDE.md` — orchestration rules, subagent map, theme
- `docs/progress.md` — what is built, what is next, dev-environment gotchas
- `docs/architecture.md` — system design and data model
- `docs/v1-scope.md` — V1 scope and the 6-week plan
- `docs/github-app-setup.md` — registering the GitHub App and the local webhook tunnel
- `docs/ui-reference/` — design reference images (`warden_design.jpg` is the source of truth)
- `.claude/agents/*.md` — the 7 subagent definitions
