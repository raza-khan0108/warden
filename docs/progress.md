# Warden build progress

Read this first when resuming. Last updated 2026-12-12, after Week 1 + UI refresh.
Specs: `docs/architecture.md` (design, data model), `docs/v1-scope.md` (scope, 6-week plan),
`CLAUDE.md` (rules, subagents, theme).

## Status
| Week | Focus | State |
|---|---|---|
| 1 | Foundations: monorepo, Compose, Postgres+pgvector, GitHub login, orgs/roles, GitHub App install, CI | **Done**, verified against the real GitHub App |
| UI | Warden Cream v2 theme from `docs/ui-reference/warden_design.jpg`, orgs page + create dialog | **Done** |
| 2 | Ingestion: repo fetch, tree-sitter chunking, issues/PRs, embeddings, Celery jobs, job status UI, webhooks, LLM-export endpoint | **Next, not started** |
| 3-6 | Retrieval/chat, MCP gateway, PR agent + approvals, evals | not started |

`main` is at `4710dee` (UI refresh), after `6318c8f` (Week 1 close-out) and `ae12b21` (Week 1).
CI (`.github/workflows/ci.yml`) is green on `main`.

## What exists
**Backend** (`backend/app/`): FastAPI app with CORS limited to `FRONTEND_URL` (credentials on).
- Auth: `api/auth.py` (GitHub OAuth login, session cookie `warden_session`, `/me`, logout);
  `services/sessions.py`, `services/github_oauth.py` (real Http client + Fake used when `ENV=test`).
- Orgs/roles: `api/orgs.py`, `services/orgs.py` (owner|member, last-owner protection with row locks).
- GitHub App: `api/github.py` (install redirect with signed state, install callback, HMAC-verified
  webhook handling `installation` created/deleted), `services/github_app.py`.
- Tenancy gates: `api/deps.py` (`current_user`, `org_context`, `require_owner`), `services/tenancy.py`.
- Models + migrations: `organizations`, `users`, `memberships`, `integrations`; Alembic `0001`
  (vector, pg_trgm), `0002` (tenancy). Celery app exists with **no tasks**.
- Tests: 78 (`backend/tests/`), including concurrent owner locking and the real OAuth client
  against a mocked transport.

**Frontend** (`frontend/`): Next 14 + Tailwind, tokens in `theme/tokens.css`, Plus Jakarta Sans.
Components in `components/` (DarkHeader, Panel, ListRow, EmptyRow, Pill, AvatarChip,
SegmentedControl, Button, TextField, Dialog, CreateOrgDialog). Pages: `/` (landing), `/orgs`
(grid, create dialog, install link). 46 vitest tests.

## Live GitHub App (local dev)
- App slug `warden-io`, owner `raza-khan0108`. Its values are in the git-ignored `.env`
  (`GITHUB_APP_ID`, `GITHUB_CLIENT_ID/SECRET`, `GITHUB_WEBHOOK_SECRET`, `GITHUB_APP_SLUG`).
- Private key lives outside the repo at `C:\Users\Raza\.warden\warden-app.pem`.
  `.env` has `GITHUB_APP_PRIVATE_KEY_PATH=/run/secrets/warden-app.pem` (a container path):
  **nothing mounts the key yet**. Mount it in `docker-compose.yml` before using it.
- Webhooks reach localhost through smee: channel `https://smee.io/fKS40utjYXCoFpoC`, forwarded with
  `npx smee-client --url <channel> --target http://localhost:8000/github/webhook`.
  It is a background process on the dev machine: restart it after a reboot.
- Real install bound: org `warden-io`, installation id `192050020`. Uninstall webhook
  verified end to end. Setup steps and gotchas: `docs/github-app-setup.md`.
- Secrets were pasted into chat during setup and have been rotated. Never paste secrets again.

## Week 2 starting point
1. **Installation tokens.** `HttpGitHubAppClient.get_installation` raises `NotImplementedError`
   (`backend/app/services/github_app.py`). First job: sign an App JWT with the private key, exchange it
   for an installation access token (cache until ~1 min before expiry), list the installation's repos.
   Needs the key mounted into `backend` and `worker`.
2. **Data model** (plan mode first, per CLAUDE.md): `repositories`, `documents`, `chunks`
   (pgvector `embedding`, `tsv`), `ingestion_jobs`, all with `org_id` and every query filtering on it.
3. Then Celery clone/fetch jobs, tree-sitter chunking, embeddings (needs `VOYAGE_API_KEY`),
   issues/PRs, webhooks for incremental updates, job status UI, LLM-export endpoint.
4. Keys not yet available: `ANTHROPIC_API_KEY`, `VOYAGE_API_KEY` (still empty in `.env`).
   Stub them behind an interface like the GitHub clients, so tests don't need live keys.

## Known limits / open items
- Documented exceptions to "every query filters by `org_id`" (each commented in code): the install
  callback's `installation_id` lookup, the webhook delete by `installation_id`, and the slug
  uniqueness check in `create_org`. Accepted.
- The webhook `installation.created` event is acknowledged but does nothing: an install is bound to an
  org only through the signed install callback.
- `TextField` is still pill-shaped and unused; the dialog inputs use the newer rounded-field style.
- Orgs page has no create-org form test against a real backend in a browser beyond mocked checks.
- Frontend `/orgs` has no auth redirect (shows a signed-out state instead).
- AWS/free-tier path is intentionally undecided (see `CLAUDE.md`).

## Dev environment notes
- Start: `docker compose up -d` (db, redis, backend, worker, frontend). After editing `.env`,
  `docker compose up -d --force-recreate backend worker`.
- **Tests use a separate database.** The dev `warden` DB holds real data. Run
  `DATABASE_URL=postgresql+psycopg://warden:warden@localhost:5432/warden_test ENV=test pytest`
  from `backend/` with `.venv/Scripts/python -m pytest`. Create it once with
  `CREATE DATABASE warden_test TEMPLATE template0` (template1 has a collation mismatch).
- The dev DB volume also contains two leftover tables, `repositories` and `repo_files`, from an
  older project. They are not ours; the migration drift test only passes on a clean database.
  Week 2's `repositories` table will collide with it: `docker compose down -v` (wipes dev data,
  including the real org and install) or rename the old table first. Decide before migrating.
- The frontend container keeps `.next` in a volume: after changing frontend code, run
  `docker compose restart frontend` or pages look stale.
- Frontend checks: `cd frontend && npm run lint && npm test && npm run build`.
- Visual checks: headless Chrome through CDP. A script that mocks `/orgs` and can click and type
  lives outside the repo at `C:\Users\Raza\.warden\shots\shoot.mjs`
  (`node shoot.mjs <url> <out.png> [none|empty|many] [w] [h] [stepsJSON] [postStatus]`).
- Windows: Git Bash has `openssl`, PowerShell does not.

## Working agreements (from this project's sessions)
- Plan mode first for anything touching the data model, auth/tenancy, or MCP gateway; wait for approval.
- Delegate to the subagents in `.claude/agents/`, then route through `test-agent` before calling
  anything done. State plainly what was and wasn't run: no claiming green without running it.
- No pushes, merges, or secret handling by subagents. The user approves commits and pushes.
- Check UI by screenshotting it, not just by HTTP status.
