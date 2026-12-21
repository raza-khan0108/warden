# Warden build progress

Read this first when resuming. Last updated 2026-12-22. Week 6 is in progress (see its section). The sign-in/home revamp
(Google login, hidden personal workspace, paste-a-link repos, 2026-12-18) and the architecture-diagram redesign (2026-12-21/22)
were committed and pushed together on 2026-12-22 (see "Product revamp" and "Architecture diagram redesign").
Specs: `docs/architecture.md` (design, data model), `docs/v1-scope.md` (scope, 6-week plan),
`CLAUDE.md` (rules, subagents, theme).

## Status
| Week | Focus | State |
|---|---|---|
| 1 | Foundations: monorepo, Compose, Postgres+pgvector, GitHub login, orgs/roles, GitHub App install, CI | **Done**, verified against the real GitHub App |
| UI | Warden Cream v2 theme from `docs/ui-reference/warden_design.jpg`, orgs page + create dialog | **Done** |
| 2 | Ingestion: installation tokens, repo fetch, tree-sitter chunking, issues/PRs, embeddings, Celery jobs, job status UI, webhooks, LLM-export endpoint | **Done.** Verified live on GitHub + Redis + Celery on 2026-12-12; Voyage not yet (no key) |
| 3 | Retrieval/chat: hybrid search, streaming chat + citations, code viewer, diagram agent, tracing, retrieval evals | **Built, verified live 2026-12-13, uncommitted.** Answer quality unverified (no Anthropic key) |
| 4 | MCP gateway + policy engine, approvals API, audit log, agent loop | **Built, uncommitted.** Offline-tested (786 pass); real GitHub write path never run |
| 5 | PR review agent, approval inbox, status sync | **Done and verified live 2026-12-16** (see Week 5 section) |
| 6 | evals/hardening | **In progress.** Part A done and pushed; Part B (evals) B1 tables, B2 loader, B3 retrieval runner, B4a chat runner + first baseline + citation fix done and pushed (`d9e06a8`); live re-measure of citations, then B4b faithfulness judge next; C (hardening), D (docs/deploy/demo) after |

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
SegmentedControl, Button, Dialog, CreateOrgDialog). Pages: `/` (landing), `/orgs`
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
  One job needed a retry (`attempts=2`) and then completed. PR #2 and its branch were closed/deleted on 2026-12-16 (see Week 5 section).
- GitHub App permissions today: contents/metadata read, issues + pull_requests **write** (needed from Week 5
  for approved actions; ingestion only reads). Events: push, pull_request, issues, issue_comment (+ review events, ignored).
- Comment bodies from bots/third parties are ingested as text: treat retrieved issue/PR text as untrusted
  input in Week 4+ (prompt-injection surface).

## Week 3: what was built (uncommitted)
- **Migrations** `0006` (conversations, messages with citations jsonb + trace_id) and `0007` (blame_cache,
  symbol_graph, agent_runs). All carry `org_id`. `agent_runs.agent_name` is plain text (no FK to `agents`; Week 4 adds it).
  Applied to the dev DB on 2026-12-13.
- **Search** `services/search.py`: pgvector cosine + `tsv` full-text (identifier-split OR query), RRF k=10 with FTS weight 0.75 as of Phase C (was k=60), filters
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

## Pre-Week-4 hardening (2026-12-13, uncommitted)
**Indexing, same input (`git archive HEAD`, 1234 chunks, local jina, CPU), `python -m app.evals.profile_ingest`:**
| Scenario | Before | After |
|---|---|---|
| Full index, embed phase | 331.3 s | 243.3 s |
| Full index, total | 335.1 s (3.68 chunks/s) | 247.0 s (5.00 chunks/s) |
| Re-index, same commit | 0.11 s | 0.06 s |
| Re-index after editing one file | not measured before | 0.17 s total, 1 of 8 chunks embedded |
- Embedding was 99% of the time; parse and DB writes are noise. Full index is ~26% faster (0.27 to 0.20 s per
  chunk) from length-sorted batches, batch size 8 (beat 16/32 in the agent's tests), a 4000-char input cap and
  thread settings. Chunk count (1234) and ignored files (7) were identical before and after, so the new
  generated/vendored skip rules removed nothing on this repo; they help on repos with protobuf, snapshots, etc.
  **Caveat:** the baseline ran while other agents were running tests on the same CPU, so part of the 26% may be
  less contention. Re-run `profile_ingest` on an idle machine before quoting it.
- The big win is **chunk reuse** (`chunks.content_hash`, migration 0008): editing one file re-embedded 1 of 8
  chunks and took 0.17 s. Existing rows have NULL hash, so each document is re-embedded once the next time its
  file changes (no backfill on purpose).
- Still CPU-bound: a first index of a new repo takes minutes, not seconds. HNSW already existed (0003/0005,
  confirmed in the live schema), so nothing was added there.
- `stats["timings"]` is stored on every job. Profile input is a git archive, so it needs no GitHub.

**LLM router** (`services/llm_providers.py`, `llm_limits.py`, `llm_router.py`; chat wired in `services/chat.py`):
- `LLM_CHAIN=ollama,groq,gemini,anthropic,fake` (ordered, config only). Empty = anthropic if keyed, else fake.
  `ENV=test` is always fake.
- Failover on 429/5xx/connection/auth only **before the first token**; a mid-stream failure ends the stream.
  429 honours Retry-After (default cooldown `LLM_DEFAULT_COOLDOWN_SECONDS`). Per-provider RPM/TPM/RPD
  counters (Redis fixed windows, in-memory fallback), circuit breaker (in-process only).
- Context budget per provider (chars/3 estimate): drops lowest-ranked sources first, then history; citations are
  validated against what was actually sent.
- **Privacy gate:** `repositories.is_private` (default true, migration 0009; synced from GitHub on connect and on
  UI re-index; owner can force private via `PATCH /orgs/{org}/repos/{id}`, cannot mark a GitHub-private repo
  public). A request touching any private (or unknown) repo may only use providers whose data policy is `local` or
  `paid_no_training`. Defaults: ollama/fake local, anthropic paid_no_training, **groq and gemini public_only**
  (override with `<P>_DATA_POLICY`). No eligible provider = explicit `no_provider` error. Note a private repo
  falling through to `fake` gives extractive text, not a real answer: run Ollama for private code.
- Privacy is **sticky per conversation**: repos cited earlier in a conversation (and its repo scope) count as
  touched, so a public-only follow-up cannot carry private history to Groq/Gemini. Langfuse generation input is
  omitted for private requests (the user question is still traced; `trace` input `{"message"}` is not redacted).
- Response cache (`llm_cache`, key = org + question + history + sent chunk text hashes + chain + prompt version)
  and per-org daily token budget (`ORG_DAILY_TOKEN_BUDGET`, 0 = off, HTTP 429 `token_budget_exceeded`).
  Budget is checked at request start, so concurrent requests can overshoot slightly.
- Tests: 477 backend pass offline (45 in `test_llm_router.py`, 11 in `test_llm_privacy.py`), ruff clean.
  Covered: 429 failover, Retry-After, breaker, RPM/TPM/RPD, 8K trimming, private repo refuses groq/gemini,
  missing repo id counts private, cache invalidation, budget, org isolation, no key/request text in errors.

**NOT verified live (do before relying on it):** Groq, Gemini and Ollama were never called. The default model
ids (`openai/gpt-oss-120b`, `gemini-3.8-flash`, Ollama `qwen2.5-coder:7b`) and the Gemini limits are guesses from
a free-tier reference list: confirm each with one real call and check AI Studio / Groq console limits. Redis
counters were only tested in memory. Streaming usage (`stream_options.include_usage`) may be ignored by some servers
(falls back to an estimate). The chat UI does not yet show the budget or no-provider errors nicely. Webhook or
worker-started full re-indexes do not refresh `github_private`; only the UI trigger does.

### How to scale (moving off free tiers)
1. **Paid LLM:** set `ANTHROPIC_API_KEY` (or point an OpenAI-compatible entry at a paid plan), put it first in
   `LLM_CHAIN`, and set its `<P>_DATA_POLICY=paid_no_training` only after reading that vendor's terms. Raise
   `<P>_RPM/_TPM/_RPD/_MAX_REQUEST_TOKENS` to your plan's limits: they are env-only, no code change.
2. **Keep free providers as overflow**, after the paid one, for public repos only (the privacy gate already
   prevents them from seeing private code).
3. **Cost control:** set `ORG_DAILY_TOKEN_BUDGET`; the cache already makes repeated questions free.
4. **Redis is shared by backend and worker** for limits; breaker state and cooldowns are per process, so with
   several API replicas each trips on its own. Move them to Redis if you run many replicas.
5. **Embeddings:** local CPU is free but slow (~5 chunks/s). A hosted embedder or a GPU worker is the next step;
   switching model means re-embedding everything, and a new dimension needs a `chunks.embedding` migration
   (currently vector(768)) and a re-run of the weak-retrieval calibration.
6. **Worker:** keep `--concurrency=1` per worker on small machines (a higher setting was OOM-killed); scale by
   adding worker containers, not threads.
7. **Infra:** Postgres+pgvector and Redis move to managed services; AWS path is still undecided (see CLAUDE.md).

## Week 4: MCP gateway, approvals, audit, agent loop (2026-12-13, uncommitted)
Plan: `C:\Users\Raza\.claude\plans\hazy-splashing-cocoa.md` (approved). Decision: **in-process tool layer** over the
GitHub REST API behind one gateway, not the official GitHub MCP server (that server takes its token at process start,
so a per-call token would mean a process per call, and it would add a second place where write tools exist).

- **Migration `0010`** (applied to the dev DB): `tool_policies`, `tool_calls`, `approvals`, `audit_logs`, plus
  `agent_runs.user_id/state/steps/conversation_id`. `audit_logs.org_id` has no FK, so deleting an org cannot cascade into
  it. Models in `app/models/{tool_policy,tool_call,approval,audit_log}.py`.
- **Registry** `app/mcp/{registry,tools}.py`. Read: `search_chunks`, `get_file_at_sha`, `list_issues`, `get_issue`,
  `list_pulls`, `get_pull`, `get_pr_diff`. Write: `post_pr_comment`, `create_issue`. Every schema is
  `additionalProperties:false`; the repo is named by `owner/name` only. Risk comes from code, never from the DB.
- **Policy** `services/policy.py`: org/global `tool_policies` rows can only tighten (disable a tool, or force approval on
  a read). A write can never resolve to auto-execute: code ignores a loose row, and the DB CHECK
  `risk <> 'write' OR requires_approval` rejects it.
- **Gateway** `app/mcp/gateway.py`: `execute(db, org_id, tool, args, run_context)`: unknown tool -> schema -> policy ->
  repo allowlist (looked up in `repositories` by org, never from model output) -> `tool_calls` row. Reads run and store a
  redacted result. Writes stop at `pending_approval` and never call a handler. `execute_approved` is the only path that
  runs a write: needs an `approvals` row (approve) and an unexpired call, then an atomic claim to `executing`.
  At-most-once: a crash leaves `executing`, never auto-retried. Only `services/approvals.py` calls it (AST test).
- **GitHub tools** `app/mcp/github_tools.py` (all write HTTP lives here, plus `FakeGitHubWriter` when `ENV=test`),
  `token_mint.py` (per-call installation token scoped to one repo and the tool's minimum permissions, never stored),
  `redact.py` (token/PEM/JWT patterns and configured secrets, applied before any write to `tool_calls`, audit, runs).
- **Approvals API** (owner only): `GET /orgs/{org}/approvals?status=`, `POST .../{id}/approve`, `POST .../{id}/reject`.
  Row lock, lazy expiry (`APPROVAL_TTL_SECONDS`, default 24h; 409 after), repeat approve returns the stored state.
  A call stuck in `approved` (process died before the claim) is finished by a repeat approve. Pending list includes reads
  that a policy row forced to need approval.
- **Audit** `services/audit.py`, `GET /orgs/{org}/audit` (owner, read-only, limit <= 200). Append-only in Postgres via
  row triggers (UPDATE/DELETE) and a statement trigger (TRUNCATE); verified on a raw connection.
- **Agent loop** `agents/gateway_agent.py`, `POST /orgs/{org}/agent/runs`, `GET .../runs/{id}`. LangGraph
  plan/act/observe/interrupt/final. No native tool-calling: the model returns one strict JSON action per step
  (`{"tool","args"}` or `{"final"}`, one repair retry). It calls tools only through `gateway.execute`; caps
  `AGENT_MAX_STEPS=8`, `AGENT_MAX_WRITES=3`. At a write the run saves redacted state in `agent_runs.state`
  (`awaiting_approval`); approving or rejecting resumes it after the approval commits (`api/approvals.py`
  `_resume_agent`, errors swallowed so an approval never rolls back). Uses the LLM router with the privacy gate (fail
  closed) and the token budget; no response cache.
- **Prompt injection**: tool results and retrieved text are wrapped as `<untrusted_data>` and escaped; there is no
  approve/policy tool; the gateway derives org, repo and installation. Worst case from injected text: pending rows (max 3
  per run) that the owner sees with full args.
- **Guards**: `tests/test_write_boundary.py` (no GitHub write call outside the gateway/allow-list),
  `tests/test_execute_approved_boundary.py`.

**Review (read-only, by a Sonnet agent; the Opus reviewer failed to start, model unavailable to subagents):**
VERIFIED WITH CAVEATS. Found and fixed: **F1** a newline in a `get_file_at_sha` path hid `..` from the schema, so httpx
collapsed the URL onto another API endpoint and bypassed the repo allowlist (reads only). Schema now uses `\Z`, forbids
control characters, `.`/`..`/empty segments, and the client re-checks. Also fixed: tests refuse a non-`*_test` database
(**F2**; the `db` fixture truncates `audit_logs`), a repeat approve finishes an `approved` call (**F6**), NUL bytes no
longer crash the gateway, and the approvals list shows forced-approval reads.

**Tests:** 786 pass, 1 skipped (live write), 0 failed; ruff clean (`.venv/Scripts/python -m pytest`, test DB).
`tests/test_week4_acceptance.py` is the "done when" flow: agent asks to comment on PR 2 -> `awaiting_approval` -> owner
approves twice -> one write -> run `completed` -> audit `requested, pending_approval, approved, executing, executed`.
It uses the fake LLM, fake writer, test DB, no network.

**NOT verified (do before relying on it):**
- The real write path: `HttpGitHubWriter` and the live token mint are tested only against `httpx.MockTransport`. No real
  comment was ever posted. `tests/live/test_live_write.py` is a skeleton, skipped unless `WARDEN_LIVE_WRITE=1` and
  `WARDEN_LIVE_REPO` are set and `ENV` is not `test`. Do not enable it without your say-so; it is not wired to post yet.
- The agent loop on a real LLM (Groq/Gemini/Ollama/Anthropic): JSON compliance is untested; free models may wrap JSON in
  code fences, which the parser rejects after one repair.
- Read tools use the cached installation token, not a per-call least-privilege one (only writes mint per call).
- **Dev stack:** the backend/worker images predate `jsonschema`. I `pip install`ed it into the running containers and
  restarted; a recreate (`up --build`, `--force-recreate`) loses it and the backend crashes on import. Rebuilding failed
  twice on pip timeouts from inside Docker. `requirements.txt` already lists it, so a rebuild on a stable network fixes it.
  On the dev stack `ENV` is not `test`, so approving a write there would post to GitHub for real.

**Open findings from the review (not fixed):**
- **F4** the approval is not bound to an args hash (a DB-level edit of `tool_calls.args` between approval and execution
  would run the edited args). Fix: store `args_sha256`, copy it into `approvals`, verify in `execute_approved`.
- **F3** the app connects as the table-owning superuser, so it could drop the audit triggers. Fix: a non-owner DB role,
  `REVOKE UPDATE, DELETE, TRUNCATE`, triggers `ENABLE ALWAYS` (deferred by the plan).
- **F5** the write-boundary test is regex-based and evadable (aliasing, `getattr`, `urllib`, new files under `mcp/`). Move
  to an AST check.
- **F7** if an installation moves to another GitHub account, old repos stay connected: confirm the repo is in
  `/installation/repositories` before a write.
- **F8** no per-org cap on pending approvals (a member can flood the inbox); denied/replayed calls write no audit row;
  `ENV=test` in production would fake-execute writes; `approvals.org_id` has no composite FK to `tool_calls`.
- Redaction matches raw tokens only (not base64/URL-encoded). `audit.record` timestamps come from an in-process clock, so
  ordering across worker processes can tie. Expiry is lazy (Celery sweep is Week 6). Runs are synchronous in the request.

## Next / open
- **Week 5**: approval inbox UI (diff/patch view), webhook-triggered PR review, issue summary and duplicates. The
  chat page has no "ask the agent" button yet; the API (`/agent/runs`) is ready.
- Before Week 5: rebuild the Docker images, run one live comment on your test repo (with your explicit go-ahead), and
  decide on F4/F7/F8 above.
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
- `TextField` was deleted in Phase C (it broke the Cream input rules); dialogs use their own rounded-field styling.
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

## Pre-Week-5 clearance: Phase B (security hardening)
- **Approval bound to args:** SHA-256 of (tool, repo, installation, args) stored at request, copied at approval,
  recomputed at execute. Mismatch or NULL fails closed (`tool.integrity_failed`). Migration 0011.
- **DB roles:** runtime connects as non-superuser `warden_app` (SELECT/INSERT only on `audit_logs`, triggers
  `ENABLE ALWAYS`); migrations run as owner via `docker compose run --rm -T migrate`. Migration 0012.
  `WARDEN_APP_DB_PASSWORD` must be set in `.env` (compose fails loudly if not).
- **Installation reconcile:** `installation`, `installation_repositories`, `repository` webhooks set
  `repositories.access_status`; non-active repos are denied, and writes re-check live coverage.
  You must subscribe the App to the **Repository** event for rename/transfer.
- **Caps, audit, boot guard:** 5 pending per member, 20 per org; replay/denied audit rows; fake writes need
  `ENV=test` + `WARDEN_ALLOW_FAKE_WRITES=1` + a `*_test` DB. CI DB is `warden_test`.
- **AST write-boundary test, scoped read tokens (60 s cache), redaction of encoded secrets + log filter.**
- **Live write verified (A4):** one real comment on PR #2 of `raza-khan0108/warden` through the gateway, approved
  via the API; exactly one on GitHub, second approve reposted nothing, no token in rows. The first attempt was
  correctly refused because the App installation covered only `leetcode`; `warden` was then added to the install.
  Script: `backend/scripts/live_github_comment.py` (needs `RUN_LIVE_GITHUB_TEST=1`). The comment is left for the owner to delete.
- Tests: 978 pass, 1 skipped; ruff clean on app/tests/scripts.

## Pre-Week-5 clearance: Phase C (quality gaps), 2026-12-14, uncommitted
Dev DB migrated to 0015 and stack rebuilt (backend, worker, frontend) on this code.
- **C1 retrieval** (migration 0013 `code_tsv`): code-aware full text (whole identifier plus parts for dotted/camelCase),
  RRF re-tuned to k=10, FTS weight 0.75. Reranker (jina-turbo, ms-marco-L12) and nomic embedder were WORSE on the tune
  set, so dropped (reranker code stays behind `RERANK_ENABLED=false`, 3-6 s/query on CPU). Voyage not run: column is
  vector(768), Voyage needs other dims, so a dim migration plus re-embed would be required.
  Eval set is now 33 cases (18 tune, 15 held-out). Held-out recall@5 67% -> 80%, MRR 0.41 -> 0.52; tune recall@5
  72% -> 94%. Live run on the dev repo, all 33: recall@1/3/5/10 = 42.4/75.8/87.9/97.0%, MRR@5 0.605. 15 held-out
  cases is small, so a few points is noise. Persistent misses: chunk-containers, voyage-ratelimit, h-validate-mermaid.
- **C2 chat:** default source filter code+docs (`source_types` opt-in for issues/PRs), issue/PR citations carry the
  GitHub https url and open in a new tab, `/file` returns url/title for them instead of a 404, typed error codes
  (`token_budget_exceeded` + reset_at, `no_provider`, `providers_unavailable`, `rate_limited`, `provider_auth`,
  `embedding_mismatch`), UI shows a distinct state for each with a retry where it makes sense.
- **C3 router:** breaker and cooldown state in Redis (atomic Lua, single half-open probe across processes), fail-open
  to memory. Uses `unlink` so the AST write-boundary test stays strict.
- **C4 ingestion** (migration 0014): `github_private` refreshed on every re-index path, tarball streamed to a temp file
  with a byte cap (`MAX_TARBALL_BYTES`, 500 MB), webhook dedupe atomic on `(repository_id, dedupe_key)` using
  `X-GitHub-Delivery`; a failed enqueue frees the key so GitHub "Redeliver" works.
- **C5 diagram** (migration 0015 `diagram_cache`): parent-folder labels, graph built by a Celery job and cached per
  (org, repo, sha), stale graph served while a newer sha builds, node cap (`DIAGRAM_MAX_NODES` 250, hard max 1000) with
  "Show more"; UI polls with a loading state. Stuck-build reset is compare-and-set. Live: 219 modules, built in seconds.
- **C7 frontend:** `/orgs/**` redirects to `/` without the session cookie, a 401 from the API sends the user to `/`.
  Your choices A/B/C applied: accent 15% tint plus 3px bar on cited lines, JetBrains Mono as `--font-mono`,
  `SegmentedControl tone="dark"`.
- **Review (read-only, Sonnet):** no rule breaks. Fixed: webhook redelivery after a broker failure, tarball size cap,
  concurrent diagram reset. Left open (low): see below.
- **Tests:** backend 1023 passed + new regressions (suite not re-run in full after the last three small fixes; the
  C4/C5 files pass, 30), ruff clean; frontend lint 0, 157 tests, build 0.
- **Open from the review:** (a) `middleware.ts` checks the cookie on the Next origin; with split domains
  (app.* / api.*) the host-only API cookie is invisible to it and every `/orgs` visit redirects, so set the cookie
  Domain or proxy `/api` through Next before the AWS deploy; (b) chat "Try again" can store the user message twice;
  (c) issue/PR url check is https-prefix only, not host-pinned; (d) diagram `_prune` can drop a newer building row;
  (e) Redis counter rollback can go negative for one window, breaker uses caller clocks; (f) `color-mix` needs
  Chrome 111 / Safari 16.2 / Firefox 113; (g) `frontend/tsconfig.tsbuildinfo` should be git-ignored; `CLAUDE.md` still
  lists `TextField`.
- **C6 partly measured (stopped at your request):** the profiler (`python -m app.evals.profile_ingest`, refuses any
  non-`_test` DB) ran once with `ENV=test`, which uses the fake hash embedder, so it is NOT a real cold number:
  252 files / 2175 chunks, full index 38.3 s of which db write 37.6 s (embed 0.46, parse 0.26, fetch 0.03);
  re-index of the same commit 0.04 s; re-index after touching one file 0.17 s (1 chunk embedded). So the db write is
  the bottleneck, not embedding. The real run (`ENV=development`, real jina embedder, `--runs 2 --touch
  backend/app/services/search.py`) was killed mid-run; its throwaway org was deleted. Machine was ~35-40% CPU
  (Docker Desktop + Chrome), not idle. Re-run tomorrow with Chrome closed, then look at why db write is ~38 s for
  2175 chunks (batching, GIN `tsv` + HNSW index maintenance, `code_tsv` per row after migration 0013).
  Side note: the profiler's fake client has no `list_installation_repos`, so every run logs a harmless
  "privacy refresh failed ... AttributeError" warning.
- **Not done yet:** C8 housekeeping
  (pg_dump then ask before dropping the 0-row `legacy_*` tables, architecture.md Week 4 update, opt-in live provider
  smoke tests), the full backend suite re-run, the Phase C commit (one commit; push needs your go for that single
  push, then wait for CI green), and the final table of every item.
- **Resume tomorrow:** nothing is committed for Phase C (about 60 changed/new files in the working tree; dev DB is at
  0015 and the stack is running on this code). Order: re-run C6 on an idle machine, C8 (ask before the legacy drop),
  full suite + ruff + frontend checks, `docs/architecture.md`, commit, push, CI, final table.

## Phase C close-out (2026-12-14)
- **C6 measured (real jina embedder, `git archive HEAD`, `warden_test`):** 1821 chunks / 168 files, full index 317.2 s
  (embed 287.3, db write 29.5, parse 0.36, fetch 0.03; 5.74 chunks/s). Embedding is 91%; the earlier "db write is the
  bottleneck" reading came from the fake embedder. Same-commit re-index 0.03 s. The `--touch` edit step reported 0 files
  changed (not investigated), so there is no real-embedder number for a one-file re-index. Machine not idle.
- **C8 done:** `legacy_*` tables dumped to `C:\Users\Raza\.warden\legacy-tables-dump.sql` and dropped from the dev DB;
  `architecture.md` updated; opt-in live provider smoke tests in `backend/tests/live/test_live_providers.py`
  (`WARDEN_LIVE_LLM=1`, never run yet, so Groq/Gemini/Ollama ids and JSON mode stay unverified).
- Full suite: backend 1025 passed, 13 skipped (live), ruff clean; frontend lint clean, 157 tests, build ok.
- Left untracked on purpose: `.codex/`, `AGENTS.md`. Not pushed.

## Week 5: PR review agent + approval inbox (2026-12-15, UNCOMMITTED, STOPPED MID-FIX)
Plan: `C:\Users\Raza\.claude\plans\sorted-juggling-moon.md` (approved). Duplicates/issue summary (part E) was **skipped on purpose**.
Defaults I chose: auto-review is opt-in per repo (`repositories.auto_review_prs`, default off) plus a manual "Review PR #" button;
the review is a fixed pipeline where CODE builds the `post_pr_comment` call (the model only returns findings); one draft per
PR head SHA; a private repo with no eligible provider is `skipped`, never a fake review.

**Built (all offline-tested, verified by me before the stop):**
- A: migration `0016` (`pr_reviews`, `repositories.auto_review_prs`), model, `PATCH /repos/{id}` takes `auto_review_prs`.
- B: `app/agents/pr_review.py` (`run_review`), shared `app/agents/llm_gate.py` (lifted out of `gateway_agent.py`).
- C: `services/pr_reviews.py`, `api/pr_reviews.py` (`POST .../pulls/{n}/review`, `GET .../reviews`), Celery task
  `warden.run_pr_review`, webhook trigger in `handle_issue_event` (non-draft open PR, actions opened/reopened/synchronize/
  ready_for_review), `approvals.supersede`, review status follows approve/reject via `mark_decided`.
- D: `GET /orgs/{org}/approvals/{id}/context`; frontend approvals page, `ApprovalDialog`, `DiffView`, `ReviewPrDialog`,
  repo auto-review switch. Screenshotted against MOCKS only (list + dialog + phone); not the repos page, Decided tab, Review PR
  dialog or the post-approve view.
- Last full green run before the fix agent started: backend **1098 passed, 13 skipped**, ruff clean; frontend lint clean,
  **179 tests**, build ok.

**Read-only review (Sonnet; the Opus reviewer is unavailable to subagents again): VERIFIED WITH CAVEATS.** Held: tool name/repo/number
never come from the model, supersede cannot reach `execute_approved`, org scoping, privacy gate, no XSS in the diff view.
Real bugs found, a fix agent was working through them when I stopped it:
1. HIGH: review stuck `running` forever after a worker dies (no reaper; manual re-request returns `existing`).
2. HIGH: review stays `awaiting_approval` after its call expires, is superseded or fails (`mark_decided` handles only executed/rejected
   and only from the HTTP path).
3. MED: a push mid-run leaves two live drafts; an out-of-order webhook retires a NEWER draft (`_retire_older`).
4. MED: markdown injection in the posted body (`[x](url)`, `![](img)`, `#123`, backticks and `@org/team` in file paths).
5. MED: `skipped` (budget / no provider) cannot be retried without a new commit.
6. MED/LOW: crash between creating the pending call and saving `tool_call_id` leaves an orphan draft; a retry makes a second one.
7. NITS: indexes on `tool_call_id` and `(org_id,status)`; repos-page poll can stack `loadReviews`; `html_url` href not pinned to github.com.
Not fixing yet: per-repo cap on pending reviews (anyone who can open PRs on an auto-review repo can fill the org's 20-pending cap),
drafts survive PR close, `auto_review_prs` is not re-checked in the worker.

**Review fixes finished (2026-12-16).** Kept the fix agent's partial work and completed it:
- 1 reaper: `reap_stuck_reviews` (`review_stuck_seconds`, 900 s); runs on every manual submit and on worker start (`worker_ready`).
  There is still no periodic Celery sweep, only those two triggers.
- 2 `mark_decided` maps expired/failed/executed/rejected calls; `review_out` shows the mapped status even before the sync ran.
- 3 `pr_updated_at` ordering (migration 0017, model, `parse_github_time`); both the manual and webhook paths pass it.
  A late event for an older SHA is stored `superseded` and retires nothing.
- 4 markdown: `_md` backslash-escapes markdown specials and neutralises `@`, `<`, `>`, control chars; `_cite` sanitises paths.
- 5 manual submit requeues a `skipped` review only for `token_budget_exceeded` / `no_provider`.
- 6 `_retire_orphan_drafts`: a re-run supersedes pending calls left by an earlier run of the same review.
- 7 nits: indexes (0017), `loadReviews` in-flight guard, `html_url` must start with `https://github.com/`.
- Not fixed on purpose: per-repo cap on pending reviews, drafts surviving PR close, `auto_review_prs` not re-checked in the worker,
  Celery `run_pr_review` retry/give-up path untested.
- **Tests (run 2026-12-16):** backend **1145 passed, 13 skipped**, ruff clean (47 new in `tests/test_pr_review_hardening.py`);
  frontend lint clean, 179 tests, build ok.
- Dev `warden` DB is still at migration **0015**; 0016/0017 not applied there. Untracked, not ours: `.codex/`, `AGENTS.md`.

**Markdown everywhere (2026-12-16, `4099f1c`).**
- `frontend/components/Markdown.tsx`: safe React-element renderer (inline code, fences, bold/italic, lists with fenced code inside items,
  quotes, rules, http(s) links only). Raw HTML stays text. Used for chat answers and finding details; citation chips still work.
- Chat system prompt is v3 and asks for Markdown (cache key changes with it).
- PR comments: `_md` keeps clean single-line `code spans` and backslash-escapes everything else (links, images, `#123`, @mentions, HTML,
  stray backticks). GitHub shows the escapes as plain `_` and `[`. Code spans were unit-tested but NOT seen on a live GitHub comment
  (the model used no backticks in the posted one).
- Tests: backend 1146 passed, 13 skipped, ruff clean; frontend lint clean, 190 tests, build ok.

**Live verification (2026-12-16, dev stack, real GitHub, Groq, Celery, owner session minted with the app's own signer):**
- Dev DB migrated to 0017; backend/worker/frontend rebuilt. The frontend container had a stale `node_modules` volume (missing
  `@xyflow/react`): fixed with `docker compose up -d --force-recreate -V frontend`. Do the same after adding any npm package.
- Review of PR #2 (docs-only) = skipped "no issues found". Review of a deliberately buggy PR #3 found 4 of 5 planted bugs on the right
  lines (missed the hardcoded password, twice). Re-request on the same SHA returns the existing review.
- Approve posted exactly one comment, a repeat approve posted nothing; reject posts nothing and a later approve is 409; audit trail
  `pending_approval, approved, executing, executed`. Context endpoint, 401/404/422 paths and cross-org 404 checked.
- Webhook path: bad signature 401, draft PR ignored, valid event created a review that the worker ran with Groq.
- Supersede with a real second commit: the older pending draft became `expired` (approve gives 409), the review `superseded`, one new
  draft; posted exactly one new comment.
- An oversized diff (my own mistake: a line-ending rewrite made PR #3 a 44k-line diff) failed cleanly with GitHub's 406 reason.
- Screenshots of the approvals list, dialog (desktop and 390px), repos page and Review PR dialog, against the real backend.
- Test cleanup (2026-12-16): PR #2 and PR #3 are closed, both test branches deleted on GitHub, the local worktree and branch
  removed. The Warden comments (7 on #2, 2 on #3) stay on the closed PRs. Lesson: never `git commit -a` in a throwaway worktree
  (line-ending rewrite made PR #3 a 44k-line diff).

**Still unverified / open after Week 5:** Decided tab, post-approve view and phone repos page only seen as text; auto-review switch
only toggled by API; worker killed mid-review (reaper); supersede through the webhook path; Groq/Gemini/Ollama JSON compliance beyond
a few calls (`WARDEN_LIVE_LLM=1` smoke tests never run); no periodic Celery sweep for stuck reviews (only on manual submit and worker
start); no per-repo cap on pending reviews; drafts survive PR close; worker does not re-check `auto_review_prs`; Celery retry/give-up
path untested; duplicate detection and issue summary (part E) skipped on purpose. Dialog shows "Diff not available" for a PR that was not
yet ingested (link to GitHub shown instead).

**Next: Week 6** (evals and hardening): see the Week 6 section below and `docs/v1-scope.md`.

## Week 6: evals and hardening (started 2026-12-16)
Plan approved 2026-12-16: A close Week 5 gaps, B evals (tables, faithfulness judge, runner, then a dashboard page or CLI only),
C hardening (rate limits, retries/timeouts, live checks, cookie-domain fix), D docs/deploy/demo. Cut order if behind: dashboard page,
then PR-review evals, then the domain fix.

**Part A: Week 5 gaps (done, committed locally, not pushed).** No migration.
- **Periodic sweep:** celery beat runs `warden.sweep_stuck` every `SWEEP_INTERVAL_SECONDS` (default 300, min 60): reaps stuck jobs and
  reviews and expires stale approvals (`approvals.expire_stale`, then `mark_decided` makes the linked review `failed`). Steps are
  independent. New `beat` service in `docker-compose.yml`; after adding a task the worker must be restarted to register it.
- **Per-repo cap:** `MAX_PENDING_REVIEWS_PER_REPO` (default 3, 0 = off) counts PRs with an open review (queued/running/
  awaiting_approval). A new SHA of a PR that already has one replaces it and is not counted. Manual request over the cap: HTTP 429
  (`ReviewCapError`). Webhook over the cap: stored `skipped`, `meta.skip_code = repo_cap`. `repo_cap` and `auto_review_off` are
  retryable skips; retrying a capped skip is itself cap-checked (bug found by the test agent, fixed).
- **Closed PRs:** a `pull_request closed` webhook calls `retire_for_closed_pr`: queued/awaiting drafts become `superseded`, the
  pending comment `expired` (approve gives 409). Works with auto-review off. A failure there never fails the webhook.
- **Worker re-check:** a `webhook`-triggered review skips (`auto_review_off`, `pr_closed`) when the flag was turned off or the PR is no
  longer open; manual reviews ignore both. `skip_code` is now also stored for `token_budget_exceeded` and `no_provider`.
- **Retry path:** `run_pr_review` retry/backoff and give-up are covered by tests.
- **Tests:** backend 1186 passed, 13 skipped, ruff clean (40 new in `tests/test_week6_part_a.py`).
- **Live:** beat sent the task and the worker ran it (`{'jobs': 0, 'reviews': 0, 'approvals': 0}`) with a 60 s interval in a throwaway
  container. The sweep has NOT yet acted on a real stuck job/review/approval on the live stack, and the cap and closed-PR paths have not
  been run against real GitHub (offline tests only).
- Still open from Week 5: UI states only seen as text, supersede via the webhook path, provider JSON compliance, Decided tab and phone
  repos page screenshots.

**Part B: evals (started 2026-12-16; plan approved, CLI first, dashboard page deferred).**
- **B1 (commit `5721269`):** migration `0018`: `eval_sets`, `eval_cases`, `eval_runs`, `eval_results`, all org-scoped; composite
  `(org_id, ...)` foreign keys keep a child row in its parent's org; check constraints on kind/split/status/rank/faithfulness. Applied to
  the dev DB (now at 0018).
- **B2 (loader):** `python -m app.evals.loader --org <uuid> [--repo <uuid>] [--set retrieval-core] [--update] [--json]` loads
  `app/evals/cases.jsonl` idempotently (slug = case id; changed cases are reported and only overwritten with `--update`, keeping the row
  id; orphans reported, never deleted). `load_cases_from_db` gives the runner DB cases. Dev DB: set `retrieval-core`, 33 cases (18 tune, 15
  heldout). 14 tests in `tests/test_eval_loader.py`.
- **`cases.jsonl` now has `line_range` on all 33 cases**, taken from the fresh index (each path+symbol mapped to exactly one chunk; two
  short ones checked by hand). The ranges are tied to the code at the indexed sha: if those functions move, re-derive them.
- **New retrieval baseline (2026-12-16, repo re-indexed at `4453c6f`: 295 docs, 2722 chunks, local jina, all 33 cases):**
  recall@1/3/5/10 = **33.3 / 57.6 / 75.8 / 87.9 %**, MRR@5 **0.485**. Before the re-index (stale index at `00ff813`) it was
  42.4 / 75.8 / 87.9 / 97.0 % and MRR 0.605. Identical with and without `line_range`, so the drop is the index, not the ranges.
  Cause: 14 of 33 cases have a TEST file ranked first (about 190 tests were added in Week 5 and Part A, and a test naming the same
  function outranks the code); 8 misses at k=5 (`chunk-containers`, `ingest-idempotent`, `h-policy-tighten-only`, `h-redact-text`,
  `h-enqueue-job`, `h-is-weak`, `h-breaker-probe`, `h-cooldown`). Nothing was tuned. Retrieval tuning is a separate task and must use
  only the tune split; candidate ideas (not done): down-rank or default-filter test files, as chat already filters issues/PRs. Chat
  retrieval is user-facing, so that needs your call.
- **B3 (retrieval runner):** `python -m app.evals.runner --org <uuid> [--repo <uuid>] [--set retrieval-core] [--split tune|heldout|all]
  [--ks 1,3,5,10] [--k 5] [--code-sha <sha>] [--json] [--compare previous] [--allow-fake]`. Scores the DB cases with the same functions as
  `app.evals.retrieval` (`summarize()` was split out of `run()`; no scoring change) and writes one `eval_runs` row (committed `running`
  before scoring, then `completed` or `failed` with a redacted error) plus one `eval_results` row per case. No chunk text is stored.
  Each run carries a version stamp: code sha (`--code-sha` or env `WARDEN_GIT_SHA`; there is no .git in the container), indexed sha,
  embedder, rrf_k/weights/rerank, chat and pr_review prompt versions. `--compare previous` prints deltas and flipped slugs against the
  last completed run of the same set/split and warns when the indexed sha, embedder or search params differ. It refuses the fake
  embedder without `--allow-fake`; an embedding mismatch aborts the run (exit 2). Exit codes: 0 ok, 2 bad input/config, 1 run failed.
  Run it in the container with `docker compose exec -T -e WARDEN_GIT_SHA=$(git rev-parse --short HEAD) backend python -m app.evals.runner ...`.
  16 tests in `tests/test_eval_runner.py`.
- **B3 live check (dev DB, 2026-12-16, index `4453c6f`):** two runs, both `completed` with 33 results each. Both reproduce the baseline
  exactly (recall@5 75.8%, MRR@5 0.485); `--compare previous` showed +0.0 on every metric and no case flipped, so the runner does not
  change scoring and the stamp is stable. Unknown org and unknown set exit 2; no run is left `running`.
- **Tests:** backend 1226 passed, 13 skipped, ruff clean.
- **B4a (chat runner, committed, not yet run against a real model):** `python -m app.evals.chat_runner --org <uuid> [--repo <uuid>]
  [--set chat-core] [--split ...] [--limit N] [--sleep S] [--resume RUN_ID] [--dry-run] [--compare previous] [--allow-fake] [--json]`.
  It does NOT call `chat.prepare()`/`stream_answer()`: eval questions never enter real chat history and the answer cache is neither read
  nor written (it would hide variance). It reuses the chat building blocks (hybrid_search, `is_weak`, `build_messages_within`,
  `router.stream`, `extract_citations`) with the same privacy gate, records token usage and honours the org budget. Each case's result is
  committed immediately, so a crash or rate limit keeps finished cases; `--resume` continues a failed/idle run only if the stamp still
  matches (indexed sha, embedder, prompt version, top_k, max_distance). Per case `judge.chat` holds weak/refused/provider/tokens/
  citations_valid/dropped/cited_expected/refusal_correct; `faithfulness_score` stays NULL until B4b. Errors are counted separately and are
  not refusals. `--dry-run` prints retrieval status, eligible providers and a token estimate with no LLM call and no run row.
  Cases: `app/evals/chat_cases.jsonl` (39 = the 33 retrieval cases verbatim + 6 off-topic `expect_refusal` heldout cases), generated by
  `python -m app.evals.build_chat_cases` (`--check` fails if stale); load with
  `python -m app.evals.loader --org <uuid> --repo <uuid> --kind chat`. Loader got `--kind retrieval|chat`; `spec` now takes part in the
  changed/unchanged comparison. 36 tests in `tests/test_eval_chat_runner.py`; backend 1262 passed, 13 skipped, ruff clean.
- **B4a dry run (dev DB, index `4453c6f`):** `chat-core` loaded (39 cases). 38 LLM calls, about 200,000 tokens estimated (3-7.5k per call).
  Eligible providers for this public repo: groq `openai/gpt-oss-120b`, gemini `gemini-3.5-flash-lite`. Only 1 of 6 off-topic cases (poetry)
  is refused by the weak-retrieval check; the other 5 retrieve something, so their refusal depends on the model itself.
- **Judge policy (your decision 2026-12-17):** Groq and Gemini only, public repo only; no Anthropic.
- **First real chat baseline (run `3947a4f4`, index `4453c6f`, 39 cases, Gemini 30 / Groq 7, 1 error `task-advisory-lock` "LLM connection
  failed"):** answered 31, refused 7, errors 1. In-scope (32): retrieval hit 87.5%, cited-expected 18.8%, citation validity 28.0%
  (9 valid / 24 dropped; 21 of 32 answers had no parseable citation). Off-topic refusal 100% (6/6), refusal_correct 97.4%.
  Tokens 149,550 in / 11,054 out. Citation failures: `path@20-22` with no sha, the prompt's example sha `0123456` copied, full 40-char
  sha, merged ranges (`@6, 127-128`), invented paths. The parser needs a 7-hex sha, so those citations are dropped. Not fixed yet.
- **Refusal scorer fix:** `is_refusal` missed "The supplied sources are insufficient..." and "I'm sorry, but the provided sources do not
  contain..." (a leading apology hid the phrase), so two correct off-topic refusals were scored as answered (it had reported 66.7% /
  92.1%). It now strips a leading apology and knows more phrasings; an apology alone, or any answer with a valid citation, is not a
  refusal. `python -m app.evals.rescore_refusals --org <uuid> --run <uuid> [--apply]` re-scores stored answers with no LLM calls
  (dry-run by default); applied to `3947a4f4` (2 cases flipped, summary recomputed). 39 tests in `test_eval_chat_runner.py`.
- **Citation fix (committed, not yet measured live):** `extract_citations` (backend `chat.py`) now resolves a marker to the one sent chunk it
  unambiguously names: same path and a line range equal to or inside the chunk's. A wrong, copied or missing sha is tolerated; a 40-char
  sha, a `5†` source-number prefix and bracketed lists (`[a.py@sha:1-5, b.py@sha:3-4]`, `[a.py@sha:1-3, 6-8]`) are accepted per part. Ambiguous
  (inside two chunks), unsent paths, reversed ranges and `start="1" end="5"` attribute text are dropped, never guessed. Source blocks now carry
  `cite="[path@sha7:start-end]"` and the prompt says to copy it (the copyable example sha is gone); `PROMPT_VERSION` 4 (answer cache is keyed
  on it). Frontend `splitCitations` mirrors the resolver so loose markers still become chips. Offline replay of baseline `3947a4f4` (re-run
  retrieval, no LLM): answers citing an expected-file chunk 6/32 -> 26/32 (upper bound: file-level, not lines or support). Tests: backend 1269
  passed / 13 skipped, ruff clean; frontend 192 passed, eslint and tsc clean. NOT done: live re-run of the 39 cases (needs your OK, about
  150k tokens), strict-vs-tolerant split in the runner, screenshot check of chips in the chat page.
- **Next:** (1) add a strict-vs-tolerant citation split to the chat runner, run the 39 cases live (Groq/Gemini, public repo, about 150k
  tokens, needs your OK) and compare with baseline `3947a4f4` (prompt version differs, so `--compare` will warn: expected);
  (2) screenshot the citation chips in the chat page (you are testing the site by hand now); (3) B4b faithfulness judge (measure variance on a
  fixed answer set first; privacy gate; cache by answer+chunks+prompt version; label as "supported by cited chunks", not "correct");
  (4) PR-review eval cases, API routes, CLI report; then Part C and D.
- **Pushed 2026-12-17:** `5d8e3a5`, `3257815`, `d9e06a8` (origin/main at `d9e06a8`). CI for `d9e06a8` passed (green). `.codex/` and `AGENTS.md` stay untracked.
- **Open items:** retrieval tuning (test files outrank code; your call); Week 5 gaps not verified live (repo cap and closed-PR vs real
  GitHub, sweep acting on a real stuck item); 1 of 39 baseline chat cases errored (`task-advisory-lock`, Gemini "LLM connection failed").

## Product revamp: sign-in, home, paste-a-link repos (2026-12-18, UNCOMMITTED)
Plan: `C:\Users\Raza\.claude\plans\robust-riding-beacon.md`. Decisions: repos added by link are **private per user** (no shared
index); orgs are **hidden, not removed** (every user gets a personal workspace; `org_id` scoping untouched).
- **Backend:** migration `0019` (users.github_id nullable + `google_sub`, `organizations.is_personal`, `repositories.source`
  installation|public_url). Google OAuth (`services/google_oauth.py`, `/auth/google/*`, `GET /auth/providers`), `GET /me/workspace`,
  `ensure_personal_workspace`, `POST /orgs/{org}/repos/from-url` (strict parser in `services/public_repos.py`, same 422 for private and
  missing), installation-free public client + `client_for_repo`, caps `MAX_PUBLIC_REPOS_PER_USER` / `FROM_URL_RATE_LIMIT`. The gateway
  refuses writes on `public_url` repos (at `execute` and `execute_approved`); PR review returns 409 for them. Setup: `docs/google-oauth-setup.md`.
- **Frontend:** new landing `/`, `/login` (GitHub + Google), `/home` (paste-a-link bar, repo grid, skeletons, optimistic card);
  `/orgs` redirects to `/home`; middleware protects `/home`, redirects to `/login`.
- **Decisions to know:** no account linking between GitHub and Google (same person = two accounts); other pages still link signed-out
  users to GitHub sign-in; the GitHub App install callback still redirects to `/orgs` (which now forwards to `/home`).
- **Tests (run 2026-12-18):** backend 1339 passed, 13 skipped, ruff clean; frontend lint clean, 235 tests, build ok.
- **Applied to the dev stack (2026-12-18):** dev DB migrated to **0019** (existing data intact: 1 user, 2 orgs, 1 repo, `source=installation`);
  backend/worker/beat/migrate images rebuilt and recreated; frontend restarted. Smoke: `/me/workspace` 401 signed out, `/auth/github/login`
  302, `/auth/google/login` 503 (no keys), `/auth/providers` = `{github: true, google: false}`.
- **Screenshots taken (2026-12-18, `C:\Users\Raza\.warden\shots\`, script `shoot3.mjs` mocks `/me/workspace`, repos list and
  providers with a fake cookie):** `landing.png`, `landing-mobile.png`, `login.png`, `login-error-mobile.png`, `home-empty.png`,
  `home-loading.png`, `home-many.png`. Layout only: they do NOT prove the live flow.
- **Not verified live:** a real GitHub sign-in through the browser; adding a real public repo by link and chatting on it; the Google
  button's disabled state and tooltip (looked like a normal outlined button in the screenshot); card hover effect; the `/home` page on a phone;
  Google sign-in (needs your OAuth client keys, see `docs/google-oauth-setup.md`, then
  `docker compose up -d --force-recreate backend worker`). Set `GITHUB_PUBLIC_TOKEN` (no scopes) in `.env` before real use: unauthenticated
  GitHub allows only 60 requests/hour.
- **Committed and pushed 2026-12-22** together with the diagram redesign (one commit). Files: `0019_google_login_public_repos.py`, `services/google_oauth.py`,
  `services/public_repos.py`, `tests/test_google_auth.py`, `tests/test_public_repos.py`, `docs/google-oauth-setup.md`. Untracked and not
  ours: `.codex/`, `AGENTS.md`. Commit and push need your explicit go.
- **Polish list (not done):**
  1. `/home` empty state shows an orange "0" badge above the title and the header jumps when the skeleton is replaced; hide the badge at 0
     and keep it in the skeleton.
  2. Landing hero has an empty right half on desktop: add a product mockup or sample cited answer.
  3. Other pages (chat, approvals, diagram) still send signed-out users to GitHub sign-in instead of `/login`; their tests expect that text.
  4. `/login` does not redirect an already signed-in user to `/home`.
  5. A 409 on add-by-link has no body, so the UI matches the existing repo by `full_name`.
  6. GitHub App install callback still lands on `/orgs` (forwards to `/home`); the "Connect a private repo" link goes to the old install flow.
  7. Visible wording still says "organization" on pages the agent did not touch (check `/orgs/[orgId]/...` headers).
- **Next (suggested order):** (1) you test the real flow: open http://localhost:3000, paste `pallets/click`, sign in with GitHub, watch it
  index, ask a question; report what breaks. (2) fix the polish list. (3) review pass (read-only reviewer) on auth and the write boundary,
  since the gateway now treats `public_url` repos differently. (4) commit, then push on your go. (5) return to Week 6: strict-vs-tolerant
  citation split, live 39-case chat re-run (about 150k tokens, needs your OK), B4b faithfulness judge, then Part C and D.

## Architecture diagram redesign (2026-12-21/22)
Plan: `C:\Users\Raza\.claude\plans\imperative-fluttering-squirrel.md`. Style reference: `gitdiagram/raza-khan0108-warden-diagram.png`
(a gitdiagram.com render: actor on top, titled layer containers, name + file nodes, verb-labelled solid/dotted edges). Decisions: only the
**AI overview** tab changed (the Graph tab is untouched), Cream look not the PNG's dark colours, the LLM returns structured JSON.
- **Contract:** `OverviewOut = {arch, source ai|fallback, provider, model, cached, sha, message}`; `arch = {actor|null, layers[{id,title,nodes[{id,name,path|null}]}],
  externals[], edges[{source,target,label,style solid|dotted}]}` (`schemas.py`: `Arch*` models, strict, `extra=forbid`). The `mermaid` field is gone.
- **Backend** (`services/diagram_overview.py`, `PROMPT_VERSION` ov3): JSON-only system prompt, `parse_model_output(text, raw)` strips fences, 8 KB cap, schema
  validation, minimum 10 nodes, **path grounding** (a node path must be an indexed module or a folder prefix of one, else it is nulled). One repair retry.
  Privacy gate, token budget, cache and `agent_runs` are unchanged; the cache stores validated JSON and re-validates on read. `fallback_arch`: folder layers (big
  folders split one level deeper, importers ordered above dependencies), up to 4 most-connected files each, aggregated cross-folder "imports" edges.
  `MAX_OUTPUT_TOKENS` 2600, 60 files in the prompt. The old Mermaid `GET .../diagram` endpoint is still there, unused by the UI.
- **Frontend** (`components/diagram/arch/`): React Flow + ELK. ELK places only the layer boxes (actor first, layers in order, externals last, via partitions); each
  layer's nodes sit in a grid of at most 4 per row. Fit stops at a readable zoom (0.62) and the canvas grows to the diagram height. Hover/select highlights a
  node's edges in orange; with more than 18 edges, labels show only for the focused node (all labels stay in a screen-reader list). Side panel with "Open file",
  PNG/SVG export, legend. `MermaidDiagram.tsx`, the `mermaid` package, `fetchDiagram` and `DiagramOut` were removed (the Graph tab's "Copy Mermaid" button
  only builds text and stays).
- **Live check (dev stack, real Groq/Gemini, `warden` repo):** overview came back `source=ai`, 25 nodes, 5 layers, every path exists in git except one folder path
  that was nulled-or-folder; screenshots of desktop, phone (before the last layout change), selected node, fallback, private-repo, budget and error states are in
  `C:\Users\Raza\.warden\shots\` (`live-arch-*.png`, `st-*.png`; script `live_arch.mjs`, real backend, optional mocked overview). PNG and SVG export produced files.
- **Tests:** diagram backend files 81 passed with the test DB, ruff clean; frontend lint, tsc, build clean, 234 tests passed (three full runs). The full 1349-test
  backend suite was green before the last fallback rewrite and node-minimum change and was NOT re-run after them. `/verify` reported `local lane exited 4`
  because its lane has no `*_test` `DATABASE_URL` (the conftest guard refuses the dev DB); not a code failure.
- **Known gaps:** AI edges can be semantically wrong (e.g. an "includes router" edge crossing nodes) and nothing checks that; the model draws about 25 nodes where the
  reference has about 25 but with weaker labels; the fallback is test-heavy and one layer clips on the right; phone width was not re-checked after the final
  layout; hover dimming and the export file contents were not inspected visually; one Graph-tab test (`loading, then nodes and counts`) timed out once under full-suite
  load and passes alone.
- **Line endings:** many working files were CRLF while the index is LF; they were normalised to LF before this commit. Watch for it again (`git ls-files --eol`).

## Working agreements (from this project's sessions)
- Plan mode first for anything touching the data model, auth/tenancy, or MCP gateway; wait for approval.
- Delegate to the subagents in `.claude/agents/`, then route through `test-agent` before calling
  anything done. State plainly what was and wasn't run: no claiming green without running it.
- No pushes, merges, or secret handling by subagents. The user approves commits and pushes.
- Check UI by screenshotting it, not just by HTTP status.
