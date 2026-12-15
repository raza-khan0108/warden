# UI reference images

Drop reference screenshots/mockups here. Claude reads them directly (PNG, JPG, WebP, PDF)
and uses them to update `frontend/theme/tokens.css`, the "Website theme" section of
`CLAUDE.md`, and `frontend/tailwind.config.ts`.

## Where things go
- `screens/`     full pages (login, orgs list, repo view, chat, PR review, approval inbox)
- `components/`  single elements (buttons, inputs, cards, pills/chips, tabs, tables, heatmap cell)
- `brand/`       logo, colour palette, typography specimens

## Naming (so I know what I'm looking at)
`<area>-<what>[-<state>].png`, lowercase, e.g.
`screens-orgs-list.png`, `components-input-focus.png`, `components-pill-approved.png`,
`brand-palette.png`. For light vs dark add `-light` / `-dark`.

## Helpful notes (optional)
Add a `NOTES.md` here for anything an image can't say: font names, exact hex values,
radius/spacing numbers, hover/focus behaviour, which screens are V1 vs later.

## Rules
- Keep each image under about 5 MB; crop to the relevant area.
- No real customer data, tokens or secrets in screenshots.

## Source of truth
`warden_design.jpg` (a "meetgen" mobile-app mock) is the theme source of truth.
Tokens in `frontend/theme/tokens.css` were block-averaged from its pixels:
`--bg-cream`, `--bg-card`, `--bg-panel`, `--bg-panel-light`, `--bg-hatch` (+ stripe),
`--bg-dark`, `--accent`, `--chip-blue/green`, status pill colours.
Derived (not sampled directly): `--accent-hover` (~8% darker), `--text-muted`,
`--text-muted-dark`, `--border-soft` (from the panel). Our own addition:
`--danger` (the reference has no error colour), `--overlay` (dialog backdrop,
`--bg-dark` at 60%) and `--radius-field` (16px text inputs). The orange page backdrop in the
image is presentation only, not an app colour.
