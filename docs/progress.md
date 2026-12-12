# Warden build progress

Read this first when resuming. Last updated 2026-12-13, after Week 3 (retrieval/chat), uncommitted.
Specs: `docs/architecture.md` (design, data model), `docs/v1-scope.md` (scope, 6-week plan),
`CLAUDE.md` (rules, subagents, theme).

## Status
| Week | Focus | State |
|---|---|---|
| 1 | Foundations: monorepo, Compose, Postgres+pgvector, GitHub login, orgs/roles, GitHub App install, CI | **Done**, verified against the real GitHub App |
| UI | Warden Cream v2 theme from `docs/ui-reference/warden_design.jpg`, orgs page + create dialog | **Done** |
| 2 | Ingestion: installation tokens, repo fetch, tree-sitter chunking, issues/PRs, embeddings, Celery jobs, job status UI, webhooks, LLM-export endpoint | **Done.** Verified live on GitHub + Redis + Celery on 2026-12-12; Voyage not yet (no key) |
| 3 | Retrieval/chat: hybrid search, streaming chat + citations, code viewer, diagram agent, tracing, retrieval evals | **Built, verified live 2026-12-13, uncommitted.** Answer quality unverified (no Anthropic key) |
| 4-6 | MCP gateway, PR agent + approvals, evals/hardening | not started |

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

## Week 3: what was built (uncommitted)
- **Migrations** `0006` (conversations, messages with citations jsonb + trace_id) and `0007` (blame_cache,
  symbol_graph, agent_runs). All carry `org_id`. `agent_runs.agent_name` is plain text (no FK to `agents`; Week 4 adds it).
  Applied to the dev DB on 2026-12-13.
- **Search** `services/search.py`: pgvector cosine + `tsv` full-text (identifier-split OR query), RRF k=60, filters
  org/repo/path/source type. Query embedder must equal stored `chunks.embedding_model` or it raises
  `EmbeddingMismatchError` (HTTP 409). `GET /orgs/{org}/search`.
- **LLM** `services/llm.py`: `AnthropicProvider` (model `ANTHROPIC_MODEL`, default `claude-sonnet-5-5`) and `FakeLLM`
  (extractive, used when `ANTHROPIC_API_KEY` is empty or `ENV=test`). **Tracing** `services/tracing.py`: Langfuse
  (`langfuse<3`, v2 client API) or no-op when keys are empty; `trace_id` is always generated and stored on messages.
- **Chat** `services/chat.py`, `api/chat.py`: `POST /orgs/{org}/chat` (SSE: meta, delta, citations, done | error),
  `GET /orgs/{org}/conversations[/{id}]` (own conversations only). Weak retrieval (no hits, or no FTS match and distance >
  `CHAT_MAX_DISTANCE`) answers "couldn't find" without calling the LLM. Sources go to the model as delimited
  `<source>` blocks, framed as untrusted data. Citations are kept only if they equal a retrieved chunk
  (`[path@sha7:start-end]`). Chat is read-only, no tools.
- **Viewer** `api/viewer.py`: `/repos/{id}/file` (from `documents.content`, `stale` flag) and `/blame` (lazy GitHub
  GraphQL via `get_blame`, cached forever per `(repo, sha, path)` in `blame_cache`; no ingestion change).
- **Diagram** `services/symbol_graph.py` (tree-sitter modules/imports/definitions for py/js/ts/tsx, built lazily and
  rebuilt when `last_indexed_sha` changes), `agents/diagram.py` (LangGraph, deterministic, strict validator, fallback
  to smaller caps, one `agent_runs` row per run), `GET /orgs/{org}/repos/{id}/diagram`.
- **Evals** `evals/cases.jsonl` (18 cases) and `python -m app.evals.retrieval --org <uuid> [--repo <uuid>] [--k 5]`.
  In the container: `docker compose exec -T backend python -m app.evals.retrieval --org ... --repo ...`.
- **Frontend**: `/orgs/[orgId]/chat`, `/orgs/[orgId]/repos/[repoId]/diagram`, `CitationChip`, `CodeViewerDialog`
  (Code / Raw / Blame), `MermaidDiagram` (mermaid 11.4.1, `securityLevel: strict`; the SVG is injected with
  `dangerouslySetInnerHTML`, the only such use). `Dialog` gained a `wide` prop. Chat/Diagram links on `/orgs` and repos.
- **Tests**: 401 backend, 92 frontend; lint and build clean. All offline. One bug found in review and fixed:
  citation paths containing `[` or `]` (Next dynamic routes) were dropped.

## Week 3 live verification (2026-12-13)
- Chat "how does the webhook signature check work?" (fake LLM): 53 streamed deltas, 3 citations
  (`api/webhooks.py` 19-24 `verify_signature`, 27-55 `github_webhook`, a test file). Clicking a chip opened the file
  with lines 19-24 highlighted. Blame returned real author/commit/date from GitHub; second call served from cache.
  Diagram rendered 40 nodes / 100 edges in headless Chrome.
- **Retrieval eval @5 (local jina): 14/18 = 77.8%, MRR 0.527.** Misses: push-incremental, chunk-containers,
  hybrid-rrf, task-advisory-lock. `webhook-hmac` ranked only 5th (a docs page above `verify_signature`).
- Stale rows: the old `running` incremental job was marked failed by hand on 2026-12-13. The repo is still
  `index_status=indexing` with `last_indexed_sha=3faaa13` while documents are at `881c55b`, so the diagram shows
  `3faaa13` and the viewer flags files stale for that sha. **Re-index the repo** to reset it.

## UI polish + worker fix (2026-12-13)
- Repos page: new `RepoCard` (identity, status, summary, Chat / Diagram / Re-index actions, indexing progress), dashed
  "Connect another repo" tile, `JobsList` (5 rows + show all, friendly kinds, relative time, duration, Retry on failed).
  Chat page: history list (`GET /conversations`), docked composer, suggested questions, scope control, role labels,
  Sources heading, Copy answer, New chat. Button gained variants; shared `StatusPill`, `Spinner`, `Skeleton`, `SelectField`.
  115 frontend tests. Retry re-indexes the whole repo (the only endpoint), even for a failed Issues & PRs job.
- **Worker OOM:** a re-index with Celery `--concurrency` 16 was OOM-killed (`OOMKilled=true`) and left a `running` job.
  `docker-compose.yml` now runs the worker with `--concurrency=1`. Not yet confirmed by a completed re-index: the repo
  is still `indexing` at `3faaa13` until you click Re-index once.

## Weak-retrieval calibration (2026-12-13, local jina)
- Measured the best vector distance among the top 8 hits for the 18 eval questions and 15 off-topic ones.
  In-scope: 0.25 to 0.58. Off-topic: 0.46 to 0.79 (12 of 15 are >= 0.62).
- `CHAT_MAX_DISTANCE` is now **0.62** and `is_weak` (`services/chat.py`) uses the **best distance among all hits**.
  The old rule (a full-text match rescued any hit) refused only 5/15 off-topic questions, because common words match
  anything. Full-text now decides only when distances are absent or meaningless (fake embedder).
- Expected at 0.62: 0/18 in-scope refused, 12/15 off-topic refused. Not refused: "chocolate chip cookies" (0.46),
  "train a puppy" (0.57), "moons of Jupiter" (0.60). Live check: webhook, Dialog and RRF questions answered with
  citations; "capital of Australia" and "poem about the ocean" refused with no LLM call.
- Small sample, one embedder. A real LLM can still say "not enough information" for borderline cases, since the system
  prompt tells it to. Script used: a throwaway in the container; fold it into `app/evals/` if you want it repeatable.

## Next / open
- Add `line_range` to some eval cases. Re-run the calibration (below) if the embedding model changes.
- Add `ANTHROPIC_API_KEY` (and Langfuse keys) to `.env` to test real answers and traces: the Anthropic and
  Langfuse paths are covered by stubs only.
- Diagram labels are file basenames, so duplicates (two `page.tsx`) look identical; first diagram request builds the
  graph synchronously; only the 40 most-connected modules are drawn.
- Chat retrieval does not filter `source_type`, so issue/PR chunks can be cited; the viewer returns 404 for those.
- Conversation history is not loaded in the UI (`GET /conversations` exists, unused).
- Styling choices outside the tokens, pending your call: accent-tinted line highlight, default mono font, dark
  wrapper around `SegmentedControl`.
- Nothing reaps stuck `running`/`queued` jobs; a dead worker leaves the repo blocked until fixed by hand.

## Carried over from Week 2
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
