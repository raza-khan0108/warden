# Warden V1 — Scope

**Goal:** Connect a GitHub org, index its repos/issues/PRs, answer
questions with citations, review PRs, and propose actions that need
human approval.

## In scope
- GitHub or Google login; each user gets a hidden personal workspace (orgs
  and roles exist in the backend but are not shown; teams/invites are
  deferred past V1)
- Add a public repo by pasting its GitHub link (read-only, private to the
  user); GitHub App install for private repos, PR review and approved writes
- Ingestion: code, docs, issues, PRs — background jobs, incremental
  updates via webhooks
- Hybrid search (pgvector + Postgres full-text), code-aware chunking
- Chat with citations (`file@commit:lines`, PR/issue links)
- PR review agent: bugs, security, missing tests — posted as a draft
- Issue summarization and duplicate detection
- Approval-gated actions: post PR comment, create issue (no merges, no
  direct code writes)
- Audit log
- Small eval set (30-50 Q&A) with retrieval hit rate + faithfulness
- Docker Compose deploy
- Code viewer, diff/patch view, blame/raw view, LLM-export,
  architecture-diagram agent (see `architecture.md` → GitHub-URL-trick
  features)

## Out of scope for V1
Slack/Jira integrations, SQL data-analyst agent, multi-agent workflows
beyond PR review, agent marketplace, billing, full dependency graph,
local/offline models.

## Done when
- Questions about your own repo return correct citations.
- A new PR produces a review draft within a couple of minutes.
- Nothing writes to GitHub without an approval record.

## Build plan (6 weeks)

| Week | Focus | Output |
|---|---|---|
| 1 | Foundations | Monorepo, Docker Compose, Postgres+pgvector, GitHub login, orgs/roles, GitHub App install, CI |
| 2 | Ingestion | Repo fetch, tree-sitter chunking, issues/PRs, embeddings, Celery jobs, job status UI, webhooks, LLM-export endpoint |
| 3 | Retrieval & chat | Hybrid search w/ rank fusion, streaming chat, citation UI (opens code/blame/raw view), architecture-diagram agent, Langfuse tracing |
| 4 | MCP gateway & policy | GitHub MCP, read/write risk classes, `tool_calls` + audit log, LangGraph agent loop |
| 5 | PR agent & approvals | Webhook-triggered review, approval inbox (with diff/patch view), approve → post comment, issue summary + duplicates |
| 6 | Evals & hardening | Eval set + dashboard, rate limits, retries, tests, docs, deploy, demo on a public repo |

If behind schedule: cut duplicate detection first, then turn the eval
dashboard into a CLI script. Protect weeks 4-5 — the gateway and
approvals are the point of the whole project.
