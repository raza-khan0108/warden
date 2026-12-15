"""Tool handlers. Read handlers use the read-only GitHubClient; ALL GitHub write HTTP calls in
the whole codebase live in this file (HttpGitHubWriter). Only gateway.py calls the write path,
and only from `execute_approved`."""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Protocol

import httpx
from sqlalchemy.orm import Session

from app.config import get_settings
from app.safety import fakes_allowed
from app.services.github_app import (
    GitHubError,
    _headers,
    _raise_for_status,
    get_github_client,
)
from app.services.search import hybrid_search

MAX_TEXT = 60_000  # cap on any single text payload stored in a tool result
MAX_ITEMS = 50


@dataclass
class HandlerContext:
    db: Session
    org_id: uuid.UUID
    repo_id: uuid.UUID
    repo_full_name: str
    installation_id: int
    read_token: str | None = None  # repo+permission scoped token minted by the gateway


def _client(ctx: HandlerContext):
    return get_github_client(ctx.installation_id, scoped_token=ctx.read_token)


def _cap(s: str) -> tuple[str, bool]:
    return (s[:MAX_TEXT], len(s) > MAX_TEXT)


def _slim(item: dict, keys: tuple[str, ...]) -> dict:
    return {k: item.get(k) for k in keys if k in item}


_ISSUE_KEYS = ("number", "title", "state", "body", "html_url", "created_at", "updated_at")
_PULL_KEYS = _ISSUE_KEYS + ("merged_at", "draft")


def _user(item: dict, out: dict) -> dict:
    u = item.get("user")
    if isinstance(u, dict):
        out["user"] = u.get("login")
    return out


def _item(item: dict, keys: tuple[str, ...]) -> dict:
    out = _user(item, _slim(item, keys))
    if isinstance(out.get("body"), str):
        out["body"], _ = _cap(out["body"])
    return out


# ------------------------------------------------------------------ read handlers

def h_search_chunks(ctx: HandlerContext, a: dict) -> dict:
    hits = hybrid_search(
        ctx.db, ctx.org_id, a["query"], k=a.get("k", 5), repository_id=ctx.repo_id,
        path_prefix=a.get("path_prefix") or None,
    )
    return {"hits": [
        {"path": h.path, "sha": h.sha, "start_line": h.start_line, "end_line": h.end_line,
         "symbol": h.symbol, "text": h.text[:4000]}
        for h in hits
    ]}


def h_get_file_at_sha(ctx: HandlerContext, a: dict) -> dict:
    text, truncated = _cap(
        _client(ctx).get_file_at_sha(
            ctx.repo_full_name, a["path"], a["sha"]
        )
    )
    return {"path": a["path"], "sha": a["sha"], "content": text, "truncated": truncated}


def h_list_issues(ctx: HandlerContext, a: dict) -> dict:
    items = _client(ctx).list_issues(ctx.repo_full_name, a.get("since"))
    return {"issues": [_item(i, _ISSUE_KEYS) for i in items[:MAX_ITEMS]], "total": len(items)}


def h_get_issue(ctx: HandlerContext, a: dict) -> dict:
    return {"issue": _item(
        _client(ctx).get_issue(ctx.repo_full_name, a["number"]),
        _ISSUE_KEYS,
    )}


def h_list_pulls(ctx: HandlerContext, a: dict) -> dict:
    items = _client(ctx).list_pulls(ctx.repo_full_name, a.get("since"))
    return {"pulls": [_item(i, _PULL_KEYS) for i in items[:MAX_ITEMS]], "total": len(items)}


def h_get_pull(ctx: HandlerContext, a: dict) -> dict:
    return {"pull": _item(
        _client(ctx).get_pull(ctx.repo_full_name, a["number"]),
        _PULL_KEYS,
    )}


def h_get_pr_diff(ctx: HandlerContext, a: dict) -> dict:
    diff, truncated = _cap(
        _client(ctx).get_pr_diff(ctx.repo_full_name, a["number"])
    )
    return {"number": a["number"], "diff": diff, "truncated": truncated}


READ_HANDLERS = {
    "search_chunks": h_search_chunks,
    "get_file_at_sha": h_get_file_at_sha,
    "list_issues": h_list_issues,
    "get_issue": h_get_issue,
    "list_pulls": h_list_pulls,
    "get_pull": h_get_pull,
    "get_pr_diff": h_get_pr_diff,
}


# ----------------------------------------------------------------------- writers

class GitHubWriter(Protocol):
    def post_pr_comment(self, token: str, repo: str, number: int, body: str) -> dict: ...
    def create_issue(
        self, token: str, repo: str, title: str, body: str, labels: list[str]
    ) -> dict: ...


class HttpGitHubWriter:
    def __init__(self, transport: httpx.BaseTransport | None = None):
        self._transport = transport
        self._base = get_settings().github_api_url.rstrip("/")

    def _post(self, token: str, path: str, payload: dict) -> dict:
        try:
            with httpx.Client(base_url=self._base, timeout=30, transport=self._transport) as c:
                resp = c.post(path, json=payload, headers=_headers(token))
        except httpx.HTTPError as e:
            raise GitHubError("POST", path, None, type(e).__name__) from None
        _raise_for_status(resp, "POST", path)
        try:
            data = resp.json()
        except ValueError:
            raise GitHubError("POST", path, resp.status_code, "invalid JSON") from None
        return {k: data.get(k) for k in ("id", "number", "html_url")}

    def post_pr_comment(self, token: str, repo: str, number: int, body: str) -> dict:
        return self._post(token, f"/repos/{repo}/issues/{int(number)}/comments", {"body": body})

    def create_issue(self, token: str, repo: str, title: str, body: str, labels: list[str]) -> dict:
        payload: dict[str, Any] = {"title": title, "body": body}
        if labels:
            payload["labels"] = labels
        return self._post(token, f"/repos/{repo}/issues", payload)


FAKE_WRITER_CALLS: list[dict] = []  # tests only; never contains tokens


def reset_fake_writer() -> None:
    FAKE_WRITER_CALLS.clear()


class FakeGitHubWriter:
    def post_pr_comment(self, token: str, repo: str, number: int, body: str) -> dict:
        FAKE_WRITER_CALLS.append(
            {"op": "post_pr_comment", "repo": repo, "number": number, "body": body,
             "has_token": bool(token)}
        )
        return {"id": len(FAKE_WRITER_CALLS), "html_url": f"https://github.test/{repo}/pull/{number}"}

    def create_issue(self, token: str, repo: str, title: str, body: str, labels: list[str]) -> dict:
        FAKE_WRITER_CALLS.append(
            {"op": "create_issue", "repo": repo, "title": title, "body": body,
             "labels": list(labels), "has_token": bool(token)}
        )
        return {"number": len(FAKE_WRITER_CALLS), "html_url": f"https://github.test/{repo}/issues/1"}


def get_github_writer() -> GitHubWriter:
    if fakes_allowed():
        return FakeGitHubWriter()
    return HttpGitHubWriter()


def run_write(handler: str, repo: str, args: dict, token: str) -> dict:
    """Execute an approved write. Called ONLY from gateway.execute_approved."""
    w = get_github_writer()
    if handler == "post_pr_comment":
        return w.post_pr_comment(token, repo, args["number"], args["body"])
    if handler == "create_issue":
        return w.create_issue(token, repo, args["title"], args["body"], args.get("labels", []))
    raise ValueError(f"no write handler {handler}")
