# Warden — Claude Code starter

This is the starting scaffold for Warden. Unzip into your existing
`warden` repo (merge with your current `.gitignore`/`LICENSE`), then:

```
cp .env.example .env     # fill in GitHub App + Anthropic keys later
claude                   # launch Claude Code from the repo root
```

Claude Code will pick up `CLAUDE.md` automatically and the subagents in
`.claude/agents/`. Start by asking it to run through Week 1 of
`docs/v1-scope.md`.

## What's included
- `CLAUDE.md` — orchestration rules, mode-switching, subagent map, theme
- `.claude/agents/*.md` — 7 subagent definitions
- `docs/architecture.md` — system design + data model
- `docs/v1-scope.md` — V1 scope + 6-week build plan
- `frontend/theme/tokens.css` — Warden Cream design tokens
- `docker-compose.yml`, `Makefile`, `.env.example` — local dev
- Minimal FastAPI + Next.js skeletons so `make dev` has something to run
