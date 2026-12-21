# Warden — Architecture

## System diagram
```
Next.js UI ──► FastAPI API ──► Postgres (pgvector, FTS)
                 │  ▲            Redis · S3/MinIO
   GitHub        │  │
   webhooks ─────┤  └── Celery workers (clone, chunk, embed)
                 ▼
          Agent service (LangGraph)
                 ▼
          MCP gateway ── policy engine ──► in-process GitHub tools (REST)
                 │
                 └─ read: auto-allow · write: create approval, wait

Tracing: Langfuse / OpenTelemetry
```

## Key decisions
- GitHub App (not just OAuth) for repo access — gives webhooks and
  fine-grained, revocable permissions.
- Postgres only for V1 — no separate search engine. pgvector + full-text
  search (hybrid) is enough at this scale.
- LangGraph interrupts pause the agent at write tools until a human
  approves. This is the product's core differentiator, not an
  afterthought — treat it as such in code review.
- Every tool call — read or write — passes through the MCP gateway and
  the policy engine. No agent calls GitHub directly.
- **Tool layer is in-process, not the official GitHub MCP server** (Week 4
  decision). That server takes its token at process start, so a per-call,
  repo-scoped installation token would need a process per call, and it would
  add a second place where write tools exist. Tools live in `app/mcp/`
  behind one gateway (`gateway.execute`); the only path that runs a write is
  `gateway.execute_approved`, called only from `services/approvals.py`.
- Approvals are bound to the call: a SHA-256 of (tool, repo, installation,
  args) is stored at request time, copied at approval, and recomputed at
  execution. A mismatch fails closed.
- The runtime connects as a non-owner DB role (`warden_app`); `audit_logs` is
  append-only via triggers (`ENABLE ALWAYS`) and the role has SELECT/INSERT
  only. Migrations run as the owner.
- LLM access goes through a router (`services/llm_router.py`): ordered
  `LLM_CHAIN`, failover only before the first token, per-provider limits and
  circuit breaker in Redis, and a privacy gate (private repos may only reach
  `local` or `paid_no_training` providers).
- Retrieval is hybrid: pgvector cosine plus code-aware full text
  (`code_tsv`), fused with RRF (k=10, FTS weight 0.75).
- **Sign-in: GitHub or Google** (migration 0019). `users.github_id` and
  `users.google_sub` are both nullable, with a CHECK that at least one is set.
  Google identity is the stable `sub`; its email is stored only when
  `email_verified`. Accounts are NOT linked across providers in V1 (no
  email-based auto-link, to avoid takeover through an unverified email).
- **Personal workspace; orgs are hidden, not removed.** Every user gets one
  `organizations` row (`is_personal=true`) with an owner membership on first
  login (`services/orgs.ensure_personal_workspace`, idempotent). The UI never
  says "organization"; `org_id` scoping is unchanged everywhere. Teams
  (inviting members) are deferred past V1.
- **Repos by link.** `repositories.source` is `installation` or `public_url`.
  `POST /orgs/{org}/repos/from-url` parses `github.com/owner/name` strictly
  (`services/public_repos.py`), checks the repo is public through an
  installation-free client (`HttpGitHubClient(public=True)`, optional
  `GITHUB_PUBLIC_TOKEN` for the rate limit), and stores it private to that
  user's workspace: no index is shared across users. `client_for_repo` picks the
  client per repo. `public_url` repos have no webhooks (manual re-index) and the
  gateway refuses every write tool for them; PR review needs the GitHub App.
  Limits: `MAX_PUBLIC_REPOS_PER_USER`, `FROM_URL_RATE_LIMIT`.

## Data model

**Tenancy**
- `organizations(is_personal)`: one personal workspace per user
- `users(github_id?, google_sub?)`
- `memberships(user_id, org_id, role)`
- `integrations(org_id, type, installation_id, encrypted_creds)`

**Content**
- `repositories(org_id, source, last_indexed_sha, index_status)`
- `documents(org_id, repository_id, source_type, path, url, commit_sha, content_hash, version, content)`
- `chunks(org_id, document_id, text, symbol, start_line, end_line, embedding, tsv, embedding_model, metadata)`

**Jobs**
- `ingestion_jobs(org_id, repository_id, kind, status, attempts, error)`

**Chat**
- `conversations(org_id, user_id)`
- `messages(conversation_id, role, content, citations jsonb, trace_id)`

**Agents**
- `agents(org_id, name, prompt, model, allowed_tools, version)`
- `agent_runs(agent_id, trigger, status, tokens, cost)`
- `tool_calls(agent_run_id, tool, args, risk, status, result)`

**Governance**
- `tool_policies(tool, risk, requires_approval)` — can only tighten; a write
  can never be auto-execute (DB CHECK)
- `tool_calls` also carries `args_sha256`; `agent_runs` carries
  `user_id, state, steps, conversation_id`
- `approvals(tool_call_id, decided_by, decision, reason, decided_at)`
- `audit_logs(org_id, actor, action, target, metadata, ts)` — append-only,
  no FK on `org_id`

**Caches and graph**
- `blame_cache`, `symbol_graph`, `diagram_cache` (per org, repo, sha), `llm_cache`

**Evals**
- `eval_sets(org_id, name)`
- `eval_cases(eval_set_id, question, expected_chunks, expected_answer)`
- `eval_runs(eval_set_id, agent_version, started_at)`
- `eval_results(eval_run_id, eval_case_id, retrieval_hit, faithfulness_score)`

Every org-scoped table carries `org_id` and every query filters on it —
this is non-negotiable, see `CLAUDE.md`.

## GitHub-URL-trick-inspired features

| Pattern | Warden feature | Status |
|---|---|---|
| github.dev / github1s | In-app read-only code viewer over indexed repo | V1 |
| `.diff` / `.patch` | PR diff view in the approval inbox | V1 |
| blame view | Per-line author shown alongside citations | V1 (extend `chunks.metadata`) |
| raw view | "Copy as text" on any cited file/chunk | V1 (trivial) |
| gitdiagram | Architecture-diagram agent (Mermaid, from a `symbol_graph` table) | V1/V2 — new work |
| gitingest | "Export for LLM" — flatten repo/selection to one text blob | V1 — new work, reused by agents too |
| gitmcp | Warden's own GitHub MCP integration | V1 (already core scope) |
| deepwiki | Warden's RAG chat + citations | V1 (already core scope) |
