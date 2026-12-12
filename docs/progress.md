# Warden build progress

Read this first when resuming. Last updated 2026-12-13, after Week 2 (ingestion).
Specs: `docs/architecture.md` (design, data model), `docs/v1-scope.md` (scope, 6-week plan),
`CLAUDE.md` (rules, subagents, theme).

## Status
| Week | Focus | State |
|---|---|---|
| 1 | Foundations: monorepo, Compose, Postgres+pgvector, GitHub login, orgs/roles, GitHub App install, CI | **Done**, verified against the real GitHub App |
| UI | Warden Cream v2 theme from `docs/ui-reference/warden_design.jpg`, orgs page + create dialog | **Done** |
| 2 | Ingestion: installation tokens, repo fetch, tree-sitter chunking, issues/PRs, embeddings, Celery jobs, job status UI, webhooks, LLM-export endpoint | **Done.** Verified live on GitHub + Redis + Celery on 2026-12-12; Voyage not yet (no key) |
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

## Week 2: what was built (uncommitted until you commit)
- **GitHub client** (`services/github_app.py`): App JWT (RS256), cached installation tokens, read-only
  `HttpGitHubClient` (repos, tarball, compare, issues, PRs, comments, PR diff) + `FakeGitHubClient`
  (`set_fake_github_data`). Key is mounted read-only into backend/worker by `docker-compose.yml`
  (`GITHUB_APP_KEY_HOST_PATH`, default `C:/Users/Raza/.warden/warden-app.pem`).
- **Data model** (migrations `0003` content, `0004` documents.content): `repositories`, `documents`,
  `chunks` (vector(1024), generated `tsv`, HNSW + GIN), `ingestion_jobs`. Deviation from architecture.md:
  `chunks` and `ingestion_jobs` also carry `org_id`.
- **Pipeline**: `services/chunking.py` (tree-sitter: py/js/ts/tsx/go/java/rust/ruby, line-window fallback,
  skip rules), `services/embeddings.py` (Voyage `voyage-code-3` when `VOYAGE_API_KEY` set and not test,
  else deterministic fake `fake-hash-1024`), `services/ingest.py` (content_hash idempotency, full +
  incremental, issues/PRs with comments + PR diffs), `workers/tasks.py` (retry/backoff, per-repo advisory lock).
- **API**: `api/repos.py` (github repos, connect, list, ingest, jobs, chunks), `api/webhooks.py`
  (`POST /webhooks/github`, `/github/webhook` kept as alias; push/pull_request/issues/issue_comment),
  `api/export.py` (gitingest-style text export). Point smee at `/webhooks/github`.
- **UI**: `/orgs/[orgId]/repos` (repo cards, connect dialog, re-index, recent jobs with polling),
  linked from `/orgs`. `Pill` gained a `failed` variant.
- **Tests**: 248 backend (incl. `test_week2_acceptance.py`: connect -> index -> signed push -> only the
  changed file re-ingested) + 64 frontend; ruff and eslint clean. All offline.

## Live verification (2026-12-12, dev stack, real App installation 192050020)
- Real GitHub: App JWT -> installation token (`token` scheme) -> repo list, tarball download and
  default-branch head all worked against `raza-khan0108/warden`.
- Real Celery + Redis: a full job (enqueued by `enqueue_job`) ran in the worker container,
  queued -> running -> completed, `last_indexed_sha=4710dee`, repo `ready`. 101 documents, 316 chunks.
- Chunk line ranges: every one of the 316 chunks equals `lines[start_line-1:end_line]` of the stored file.
- Idempotency: re-running the full job changed nothing (101 files unchanged).
- Webhook through the running API: signed push -> 200, bad signature -> 401. With one file's hash made
  stale, the push enqueued an incremental job that re-ingested exactly that file (version 1 -> 2);
  every other document and chunk was untouched.
- Issues/PR job ran to completion live, but that repo has no issues or PRs, so it ingested 0.
  The issue/PR/diff content path is covered by offline tests only.
- **Embeddings: local is the default (2026-12-12).** `EMBEDDING_PROVIDER=local|voyage|fake` (tests always fake).
  Local = fastembed `jinaai/jina-embeddings-v2-base-code`, **768 dims**, cached in the `fastembed_cache` docker
  volume (`/models`, ~615 MB), no rate limit, no account, no cost. Migration `0005` resized `chunks.embedding`
  to `vector(768)` and NULLed existing embeddings; ingest re-embedded everything via the model-switch logic
  (no version bumps).
- Timing, same repo (316 chunks, 90 files re-embedded): **Voyage voyage-code-4 on free limits: 604 s**
  (throttled to 3 RPM/10K TPM). **Local: 267.8 s** including the one-time model download; warm embedding
  alone is 195 s on this machine's CPU (~1.6 chunks/s), so local is ~2.3x faster here but not instant.
- Search sanity check, query "verify the GitHub webhook HMAC signature": Voyage ranked `api/github.py`
  `webhook` (83-113) first. Local (jina) ranks three webhook *test* functions above it, and `webhook` is 4th
  (distance 0.39). Both find the right area; Voyage was sharper. Judge retrieval with the Week 6 evals.
- Voyage is optional: it needs `EMBEDDING_PROVIDER=voyage` AND a dimension in {256,512,1024,2048}, so switching
  back requires a dim migration (the column is 768); `get_embedder()` raises `ConfigError` on a mismatch.
  `voyage-code-3` has no free tokens ($0.18/M); `voyage-code-4` is on the 200M free tier. Never add a card
  unless you intend to be billed. `.env` now holds EMBEDDING_PROVIDER/MODEL/DIM for local.
- Limiter (Voyage only) is per embedder instance: run one worker / concurrency 1 if you use Voyage.
- **Real GitHub push via smee (2026-12-12):** a one-file commit (`3faaa13`, `docs/webhook-smoke-test.md`) on
  `main` produced exactly one `incremental` job (paths = that file, files_added 1, 1 chunk) with no other
  documents touched. smee forwards to `/github/webhook` (alias); `/webhooks/github` is the canonical path.
- **Issues/PRs live:** test issue #1 and PR #2 (branch `test/warden-pr-smoke`) with comments, created via
  webhooks `issues`/`pull_request`/`issue_comment`. Result: `issue issues/1` (1 comment, 2 chunks), `pr pulls/2`
  (4 comments incl. 3 third-party review bots, diff stored 263 chars, 5 chunks), all embedded with jina 768.
  One job needed a retry (`attempts=2`) and then completed. These test items are still open on GitHub.
- GitHub App permissions today: contents/metadata read, issues + pull_requests **write** (needed from Week 5
  for approved actions; ingestion only reads). Events: push, pull_request, issues, issue_comment (+ review events, ignored).
- Comment bodies from bots/third parties are ingested as text: treat retrieved issue/PR text as untrusted
  input in Week 4+ (prompt-injection surface).

## Next: Week 3 (retrieval/chat)
- FTS config is `simple`, so `parse_config` tokenises as `parse` + `config`: consider a code-aware tsvector
  or trigram (pg_trgm is installed) for identifier search.
- Webhook dedupe is read-then-write (concurrent duplicates can both enqueue; harmless, jobs are idempotent).
- Tarballs are held in memory; very large repos need streaming.

## Known limits / open items
- Dev DB has `legacy_*` tables (see Dev environment notes); not part of our schema.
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
- The dev DB volume held two tables from an older project (`repositories`, `repo_files`, both empty).
  On 2026-12-12 they were renamed to `legacy_repositories` / `legacy_repo_files` (indexes, constraints and
  sequences too) so Week 2's own `repositories` table can be created. Nothing was deleted; the original
  schema is saved at `C:\Users\Raza\.warden\legacy-repositories-schema.sql`. They are not ours: drop them
  whenever you like. The migration drift test still only passes on a clean database (`warden_test`).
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
