# GitHub App + OAuth setup (manual, one-time)

Registering the App needs your GitHub account and produces secrets. Do it yourself
in the browser. Never paste the private key, client secret or webhook secret into
chat, commits or CI logs. They live in `.env` (git-ignored) and the `.pem` file
lives outside the repo (for example `C:\Users\<you>\.warden\`).

## 1. Register the GitHub App
GitHub > Settings > Developer settings > GitHub Apps > New GitHub App.

| Field | Value |
|---|---|
| Name | unique name; its URL slug (`github.com/apps/<slug>`) becomes `GITHUB_APP_SLUG` |
| Homepage URL | `http://localhost:3000` |
| Callback URL | `http://localhost:8000/auth/github/callback` (**required**, otherwise login fails with "must be configured with a callback URL") |
| Request user authorization (OAuth) during installation | **unchecked**. When on, GitHub ignores the Setup URL and the install never reaches our callback. |
| Setup URL | `http://localhost:8000/github/install/callback`, with **Redirect on update** ticked. **Required**: when blank, the install succeeds on GitHub but Warden never records it. |
| Webhook > Active | ticked, URL = your smee channel (step 3) |
| Webhook secret | generate locally (below); never paste it anywhere public |
| Where can it be installed | Only on this account |

Permissions (read-only for V1; writes go through the approval gateway in Week 4):
Contents, Issues, Pull requests, Metadata: Read-only. Subscribe to: Installation
(Pull request and Issues events are Week 2+).

Generate a webhook secret without `openssl` (PowerShell):
```powershell
$b = New-Object byte[] 32; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b); -join ($b | ForEach-Object { '{0:x2}' -f $_ })
```

## 2. Fill `.env`
- `GITHUB_APP_SLUG`, `GITHUB_APP_ID` (App settings page)
- `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET` (same page; the secret is shown once)
- `GITHUB_WEBHOOK_SECRET` (must equal the value saved on GitHub)
- `GITHUB_APP_PRIVATE_KEY_PATH`: path to the `.pem`. Nothing reads it until Week 2;
  when it does, mount the file into the container (compose `volumes`/secrets).

After editing `.env`, recreate the containers: `docker compose up -d --force-recreate backend worker`.

## 3. Webhook delivery to localhost
GitHub cannot reach `localhost`. Forward a smee.io channel:
```
npx smee-client --url https://smee.io/<your-channel> --target http://localhost:8000/webhooks/github
```
Leave it running while testing. The channel URL is semi-public: the HMAC check is
what keeps forged events out, so keep the webhook secret private. (`/github/webhook` is kept as an alias of `/webhooks/github`.)

## 4. Verify (done once on 2026-12-12; all passed)
1. `make dev`, open `http://localhost:3000`, sign in with GitHub, land on `/orgs`.
2. Create an org with the form, click **Install GitHub App**, install on your account.
3. Backend log shows `GET /github/install/callback?installation_id=...` (302) and
   `integrations` has one row bound to that org.
4. Uninstall on GitHub: an `installation.deleted` webhook returns 200 and the row is removed.
   (GitHub > App settings > Advanced > Recent Deliveries shows each delivery; Redeliver to retry.)

## Local gotchas
- **Tests use their own database.** The dev `warden` database is not clean: run
  `DATABASE_URL=postgresql+psycopg://warden:warden@localhost:5432/warden_test ENV=test pytest`
  (create it once with `CREATE DATABASE warden_test TEMPLATE template0`). Running the
  suite against the dev database writes fake users/orgs into it.
- **Stale frontend after file changes.** The dev container keeps `.next` in a volume.
  If a page doesn't pick up new code, `docker compose restart frontend`.
- **CORS.** The browser calls the API cross-origin. The API allows only `FRONTEND_URL`,
  with credentials.

## Known gap
`HttpGitHubAppClient.get_installation` still raises `NotImplementedError`. Minting
installation tokens (a JWT signed with the private key) is Week 2 work, needed once
ingestion calls the GitHub API.
