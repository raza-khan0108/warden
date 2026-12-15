from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import (
    agent,
    approvals,
    audit,
    auth,
    chat,
    diagram,
    export,
    github,
    orgs,
    repos,
    search,
    viewer,
    webhooks,
)
from app.config import get_settings
from app.mcp.redact import install_log_redaction, register_configured_secrets
from app.safety import assert_boot_safe

# Refuse to boot in an unsafe fake-writes configuration, before anything can run.
assert_boot_safe()
register_configured_secrets()
install_log_redaction()

app = FastAPI(title="Warden API")

# The browser calls the API cross-origin (frontend :3000 -> API :8000) with the session
# cookie, so allow exactly the configured frontend origin with credentials (never "*").
app.add_middleware(
    CORSMiddleware,
    allow_origins=[get_settings().frontend_url],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["Content-Type"],
)

app.include_router(auth.router)
app.include_router(orgs.router)
app.include_router(github.router)
app.include_router(repos.router)
app.include_router(export.router)
app.include_router(search.router)
app.include_router(chat.router)
app.include_router(viewer.router)
app.include_router(diagram.router)
app.include_router(webhooks.router)
app.include_router(agent.router)
app.include_router(approvals.router)
app.include_router(audit.router)


@app.get("/health")
def health():
    return {"status": "ok"}
