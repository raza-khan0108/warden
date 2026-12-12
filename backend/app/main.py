from fastapi import FastAPI

from app.api import auth, github, orgs

app = FastAPI(title="Warden API")

app.include_router(auth.router)
app.include_router(orgs.router)
app.include_router(github.router)


@app.get("/health")
def health():
    return {"status": "ok"}
