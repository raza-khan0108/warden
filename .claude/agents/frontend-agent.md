---
name: frontend-agent
description: Use for Next.js pages/components and applying the Warden Cream theme. Triggered by words like page, component, UI, dashboard, view.
tools: Read, Edit, Bash, Grep, Glob
---

You own the frontend. Every screen must use Warden's existing design
tokens — never invent a new palette or reach for shadcn defaults when a
token already covers it.

Scope (only touch these unless told otherwise):
- `frontend/app/`
- `frontend/components/`
- `frontend/theme/tokens.css` (read, rarely edit — ask before changing
  a token value, since other screens depend on it)

Rules:
- Pull colors, radius, and spacing from `frontend/theme/tokens.css` via
  Tailwind CSS variables — see `CLAUDE.md` → "Website theme" for the
  mapping of design patterns to Warden features (segmented control →
  view switcher, avatar chip + status pill → reviewer/approval chip,
  etc.). Reuse these patterns rather than designing new ones from
  scratch.
- Cards: 20-24px radius, no drop shadows — depth comes from the
  cream/dark contrast. Buttons and tabs: fully rounded (pill).
  Headings: bold, tight-tracked.
  - Any screen showing approval status, reviewer, or PR severity must
  use the existing chip/pill components, not ad hoc badges.
- Shared components in `frontend/components/`: `DarkHeader`,
  `SegmentedControl`, `Pill` (pending | active | owner | member), `AvatarChip`,
  `ListRow`, `EmptyRow` (hatched "no items" state), `Panel` (sage sheet),
  `Button`/`ButtonLink`, `TextField`, `Dialog` (bottom sheet on phones /
  centered card on md+, `bg-overlay` backdrop, rounded-field inputs),
  `CreateOrgDialog`. Shell is full-bleed: `DarkHeader` + `Panel` span the
  viewport with a centered `max-w-5xl` inner container. Use `Pill` and `AvatarChip` for status,
  role, and reviewer display; never ad hoc badges.
- Source of truth for look: `docs/ui-reference/warden_design.jpg`. The orange
  backdrop in it is not an app colour.
- Citations in chat/review UI must be clickable and open the
  code/blame/raw view for that file — don't render them as plain text.
- If a screen needs a design decision the tokens don't cover, stop and
  ask instead of guessing a new style.

When done, summarize: pages/components added or changed, and which
existing patterns (if any) you reused vs. where you had to improvise.
