# Google sign-in setup

Warden signs users in with Google through the OAuth 2.0 authorization-code flow
(scopes `openid email profile`). Until the keys below are set, `GET /auth/providers` reports
`"google": false` and the Google button is disabled.

## 1. Create the OAuth client

1. Open the Google Cloud console, select (or create) a project.
2. APIs & Services > OAuth consent screen: choose External, set an app name and support email.
   While the app is in "Testing", add your own Google account under Test users.
3. APIs & Services > Credentials > Create credentials > OAuth client ID.
   - Application type: Web application.
   - Authorized redirect URI: `http://localhost:8000/auth/google/callback`
     (for a deployed backend use `https://<api-host>/auth/google/callback` and set
     `GOOGLE_REDIRECT_URI` to the same value).
4. Copy the client ID and client secret.

## 2. Configure Warden

In your untracked `.env` (never commit it):

```
GOOGLE_CLIENT_ID=<client id>
GOOGLE_CLIENT_SECRET=<client secret>
# only if the backend is not at http://localhost:8000:
# GOOGLE_REDIRECT_URI=https://<api-host>/auth/google/callback
```

Restart the backend. `GET /auth/providers` should now return `{"github": ..., "google": true}`.

## Behaviour notes

- The identity key is Google's stable `sub`. The email is stored only when Google reports
  `email_verified: true`.
- GitHub and Google accounts are never linked automatically: the same person using both gets two
  Warden accounts (each with its own personal workspace).
- If the user declines on Google's screen they are sent to `/login?error=access_denied`.
