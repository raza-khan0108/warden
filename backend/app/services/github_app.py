"""GitHub App clients: App-level (installation lookup) and installation-scoped read-only client.

All GitHub calls here are GET, except the token exchange (POST access_tokens), which
mints a short-lived installation token and writes nothing to any repo.
Tokens and JWTs are never included in exception messages or logs.
"""
import io
import json
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO, Callable, Protocol
from urllib.parse import quote, urlencode, urlparse

import httpx
import jwt

from app.config import get_settings
from app.mcp.redact import register_secret
from app.safety import fakes_allowed

FIXTURE_DIR = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "github"
_API_VERSION = "2022-11-28"
_TOKEN_SKEW_SECONDS = 60


class GitHubError(RuntimeError):
    """Non-2xx / transport failure. Message carries method, path and status only."""

    def __init__(self, method: str, path: str, status: int | None, detail: str = ""):
        self.method = method
        self.path = path
        self.status = status
        msg = f"GitHub {method} {path} failed with status {status}"
        if detail:
            msg += f": {detail}"
        super().__init__(msg)


@dataclass
class InstallationInfo:
    id: int
    account_login: str


# ---------------------------------------------------------------- auth helpers

def make_app_jwt(app_id: str, private_key_pem: str | bytes, now: float | None = None) -> str:
    t = int(now if now is not None else time.time())
    claims = {"iss": str(app_id), "iat": t - 60, "exp": t + 9 * 60}
    return jwt.encode(claims, private_key_pem, algorithm="RS256")


def _read_private_key() -> bytes:
    path = get_settings().github_app_private_key_path
    if not path:
        raise GitHubError("-", "-", None, "GITHUB_APP_PRIVATE_KEY_PATH is not configured")
    try:
        return Path(path).read_bytes()
    except OSError as e:
        detail = f"cannot read private key file ({type(e).__name__})"
        raise GitHubError("-", "-", None, detail) from None


def _parse_ts(value: str) -> float:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def _raise_for_status(resp: httpx.Response, method: str, path: str) -> None:
    if resp.status_code >= 300:
        # Only GitHub's short "message" field; never headers/body dumps.
        detail = ""
        try:
            body = resp.json()
            if isinstance(body, dict) and isinstance(body.get("message"), str):
                detail = body["message"][:200]
        except ValueError:
            pass
        raise GitHubError(method, path, resp.status_code, detail)


# ------------------------------------------------------------ App-level client

class GitHubAppClient(Protocol):
    def get_installation(self, installation_id: int) -> InstallationInfo: ...


class FakeGitHubAppClient:
    def get_installation(self, installation_id: int) -> InstallationInfo:
        return InstallationInfo(id=installation_id, account_login="fake-account")


class HttpGitHubAppClient:
    def get_installation(self, installation_id: int) -> InstallationInfo:
        s = get_settings()
        path = f"/app/installations/{installation_id}"
        token = make_app_jwt(s.github_app_id, _read_private_key())
        try:
            with httpx.Client(base_url=s.github_api_url, timeout=30) as c:
                resp = c.get(path, headers=_headers(token, bearer=True))
        except httpx.HTTPError as e:
            raise GitHubError("GET", path, None, type(e).__name__) from None
        _raise_for_status(resp, "GET", path)
        data = resp.json()
        return InstallationInfo(id=int(data["id"]), account_login=data["account"]["login"])


def get_github_app_client() -> GitHubAppClient:
    if fakes_allowed():
        return FakeGitHubAppClient()
    return HttpGitHubAppClient()


def _headers(token: str, bearer: bool = False, accept: str = "application/vnd.github+json") -> dict:
    h = {
        "Accept": accept,
        "X-GitHub-Api-Version": _API_VERSION,
        "User-Agent": "warden-ingest",
    }
    if token:  # an empty token means an unauthenticated (public-only) request
        h["Authorization"] = f"Bearer {token}" if bearer else f"token {token}"
    return h


# ------------------------------------------------- installation-scoped client

class GitHubClient(Protocol):
    def list_installation_repos(self) -> list[dict]: ...
    def get_repo(self, full_name: str) -> dict: ...
    def get_default_branch_sha(self, full_name: str, branch: str) -> str: ...
    def download_tarball(self, full_name: str, sha: str) -> bytes: ...
    def download_tarball_to(self, full_name: str, sha: str, dest: BinaryIO) -> int: ...
    def compare(self, full_name: str, base: str, head: str) -> list[dict]: ...
    def list_issues(self, full_name: str, since: str | None = None) -> list[dict]: ...
    def list_pulls(self, full_name: str, since: str | None = None) -> list[dict]: ...
    def list_issue_comments(self, full_name: str, number: int) -> list[dict]: ...
    def get_pr_diff(self, full_name: str, number: int) -> str: ...
    def get_blame(self, full_name: str, sha: str, path: str) -> list[dict]: ...
    def get_file_at_sha(self, full_name: str, path: str, sha: str) -> str: ...
    def get_issue(self, full_name: str, number: int) -> dict: ...
    def get_pull(self, full_name: str, number: int) -> dict: ...


# installation_id -> (token, expires_at_epoch). In-process cache.
_token_cache: dict[int, tuple[str, float]] = {}
_token_lock = threading.Lock()


def clear_token_cache() -> None:
    with _token_lock:
        _token_cache.clear()


class HttpGitHubClient:
    def __init__(
        self,
        installation_id: int,
        *,
        clock: Callable[[], float] = time.time,
        transport: httpx.BaseTransport | None = None,
        token: str | None = None,
        public: bool = False,
    ):
        self.installation_id = installation_id
        # Installation-free client for public repos: no installation token is ever minted;
        # `token` (optional no-scope PAT) is sent as-is, or no Authorization header at all.
        self._public = public
        # A repo+permission scoped token minted by the gateway (app.mcp.token_mint). When set it
        # is used for every request instead of the installation-wide cached token.
        self._scoped_token = token
        self._clock = clock
        self._transport = transport
        self._base = get_settings().github_api_url.rstrip("/")

    def _client(self) -> httpx.Client:
        return httpx.Client(
            base_url=self._base, timeout=60, follow_redirects=True, transport=self._transport
        )

    # -- token
    def _installation_token(self) -> str:
        # RESIDUAL RISK: ingestion/sync/viewer still use the installation-wide token (needs the
        # installation's full repo list). Only gateway READ tools pass a scoped `token=`.
        if self._public:
            return self._scoped_token or ""
        if self._scoped_token:
            return self._scoped_token
        now = self._clock()
        with _token_lock:
            cached = _token_cache.get(self.installation_id)
            if cached and cached[1] - _TOKEN_SKEW_SECONDS > now:
                return cached[0]
        s = get_settings()
        path = f"/app/installations/{self.installation_id}/access_tokens"
        app_jwt = make_app_jwt(s.github_app_id, _read_private_key(), now)
        try:
            with self._client() as c:
                resp = c.post(path, headers=_headers(app_jwt, bearer=True))
        except httpx.HTTPError as e:
            raise GitHubError("POST", path, None, type(e).__name__) from None
        _raise_for_status(resp, "POST", path)
        data = resp.json()
        token, expires_at = data["token"], _parse_ts(data["expires_at"])
        with _token_lock:
            _token_cache[self.installation_id] = (token, expires_at)
        register_secret(token, max(60.0, expires_at - now + 60))
        return token

    # -- low level
    def _request(
        self, c: httpx.Client, url: str, params: dict | None = None, accept: str | None = None
    ) -> httpx.Response:
        path = urlparse(url).path or url
        kw = {"accept": accept} if accept else {}
        try:
            resp = c.get(url, params=params, headers=_headers(self._installation_token(), **kw))
        except httpx.HTTPError as e:
            raise GitHubError("GET", path, None, type(e).__name__) from None
        _raise_for_status(resp, "GET", path)
        return resp

    def _paginate(
        self, path: str, params: dict | None = None, key: str | None = None
    ) -> list[dict]:
        out: list[dict] = []
        params = {"per_page": 100, **(params or {})}
        with self._client() as c:
            url: str | None = path
            while url:
                resp = self._request(c, url, params)
                body = resp.json()
                out.extend(body[key] if key else body)
                nxt = resp.links.get("next", {}).get("url")
                # Never follow a Link off the API host (would leak the token).
                if nxt and urlparse(nxt).netloc != urlparse(self._base).netloc:
                    raise GitHubError("GET", path, None, "pagination link points to a foreign host")
                url, params = nxt, None  # next URL already carries its query string
        return out

    # -- API
    def list_installation_repos(self) -> list[dict]:
        return self._paginate("/installation/repositories", key="repositories")

    def get_repo(self, full_name: str) -> dict:
        """GET /repos/{owner}/{name}. `full_name` must come from the strict URL parser."""
        with self._client() as c:
            return self._request(c, f"/repos/{full_name}").json()

    def get_default_branch_sha(self, full_name: str, branch: str) -> str:
        with self._client() as c:
            return self._request(c, f"/repos/{full_name}/commits/{branch}").json()["sha"]

    def download_tarball_to(self, full_name: str, sha: str, dest: BinaryIO) -> int:
        """Stream the tarball into `dest` chunk by chunk (never fully in memory); returns bytes
        written. Redirects to codeload; httpx drops Authorization on cross-origin redirects."""
        path = f"/repos/{full_name}/tarball/{sha}"
        written = 0
        try:
            with self._client() as c, c.stream(
                "GET", path, headers=_headers(self._installation_token())
            ) as resp:
                if resp.status_code >= 300:
                    resp.read()  # error bodies are small; needed for GitHub's message
                _raise_for_status(resp, "GET", path)
                for part in resp.iter_bytes(1024 * 256):
                    dest.write(part)
                    written += len(part)
                    if written > get_settings().max_tarball_bytes:
                        raise GitHubError("GET", path, None, "tarball too large")
        except httpx.HTTPError as e:
            raise GitHubError("GET", path, None, type(e).__name__) from None
        return written

    def download_tarball(self, full_name: str, sha: str) -> bytes:
        buf = io.BytesIO()
        self.download_tarball_to(full_name, sha, buf)
        return buf.getvalue()

    def compare(self, full_name: str, base: str, head: str) -> list[dict]:
        files = self._paginate(f"/repos/{full_name}/compare/{base}...{head}", key="files")
        out = []
        for f in files:
            status = f.get("status", "modified")
            if status not in ("added", "modified", "removed", "renamed"):
                status = "modified"  # changed / copied / unchanged
            out.append(
                {
                    "path": f["filename"],
                    "status": status,
                    "previous_path": f.get("previous_filename"),
                }
            )
        return out

    def list_issues(self, full_name: str, since: str | None = None) -> list[dict]:
        params = {"state": "all", "sort": "updated", "direction": "desc"}
        if since:
            params["since"] = since
        items = self._paginate(f"/repos/{full_name}/issues", params)
        return [i for i in items if "pull_request" not in i]  # the issues API includes PRs

    def list_pulls(self, full_name: str, since: str | None = None) -> list[dict]:
        params = {"state": "all", "sort": "updated", "direction": "desc"}
        items = self._paginate(f"/repos/{full_name}/pulls", params)
        if since:  # pulls endpoint has no `since`
            items = [p for p in items if p.get("updated_at", "") >= since]
        return items

    def list_issue_comments(self, full_name: str, number: int) -> list[dict]:
        return self._paginate(f"/repos/{full_name}/issues/{number}/comments")

    def get_pr_diff(self, full_name: str, number: int) -> str:
        with self._client() as c:
            return self._request(
                c, f"/repos/{full_name}/pulls/{number}", accept="application/vnd.github.diff"
            ).text

    def get_file_at_sha(self, full_name: str, path: str, sha: str) -> str:
        """Raw file text at a commit (GET contents API, raw media type)."""
        # Defense in depth behind the tool schema: a `.`/`..` segment would let httpx collapse the
        # URL onto another API endpoint, escaping the repo allowlist.
        if any(seg in ("", ".", "..") for seg in path.split("/")) or any(
            ord(ch) < 0x20 or ord(ch) == 0x7F for ch in path
        ):
            raise GitHubError("GET", "/contents", None, "invalid path")
        with self._client() as c:
            return self._request(
                c,
                f"/repos/{full_name}/contents/{quote(path, safe='/')}",
                params={"ref": sha},
                accept="application/vnd.github.raw+json",
            ).text

    def get_issue(self, full_name: str, number: int) -> dict:
        with self._client() as c:
            return self._request(c, f"/repos/{full_name}/issues/{int(number)}").json()

    def get_pull(self, full_name: str, number: int) -> dict:
        with self._client() as c:
            return self._request(c, f"/repos/{full_name}/pulls/{int(number)}").json()

    def get_blame(self, full_name: str, sha: str, path: str) -> list[dict]:
        """Read-only GraphQL query (POST /graphql carries a query, never a mutation).

        Returns normalized ranges: start_line, end_line, author, login, date, commit_sha,
        message_summary."""
        gql_path = "/graphql"
        owner, _, name = full_name.partition("/")
        body = {
            "query": _BLAME_QUERY,
            "variables": {"owner": owner, "name": name, "oid": sha, "path": path},
        }
        try:
            with self._client() as c:
                resp = c.post(gql_path, json=body, headers=_headers(self._installation_token()))
        except httpx.HTTPError as e:
            raise GitHubError("POST", gql_path, None, type(e).__name__) from None
        _raise_for_status(resp, "POST", gql_path)
        try:
            data = resp.json()
        except ValueError:
            raise GitHubError("POST", gql_path, resp.status_code, "invalid JSON") from None
        if not isinstance(data, dict) or data.get("errors"):
            raise GitHubError("POST", gql_path, resp.status_code, "GraphQL error")
        try:
            obj = data["data"]["repository"]["object"]
            ranges = obj["blame"]["ranges"]
        except (KeyError, TypeError):
            raise GitHubError("POST", gql_path, 404, "Not Found") from None
        out = []
        for r in ranges:
            commit = r.get("commit") or {}
            author = commit.get("author") or {}
            out.append(
                {
                    "start_line": int(r["startingLine"]),
                    "end_line": int(r["endingLine"]),
                    "author": author.get("name"),
                    "login": (author.get("user") or {}).get("login"),
                    "date": author.get("date"),
                    "commit_sha": commit.get("oid"),
                    "message_summary": commit.get("messageHeadline"),
                }
            )
        return out


_BLAME_QUERY = (
    "query($owner:String!,$name:String!,$oid:GitObjectID!,$path:String!){"
    "repository(owner:$owner,name:$name){object(oid:$oid){... on Commit{"
    "blame(path:$path){ranges{startingLine endingLine commit{oid messageHeadline "
    "author{name date user{login}}}}}}}}}"
)


# ------------------------------------------------------------------- fake client

_fake_data: dict[str, Any] = {}


def set_fake_github_data(data: dict[str, Any] | None) -> None:
    """Install in-memory data for FakeGitHubClient (None clears it).

    Shape (all keys optional):
      repos: [repo dict]; branches: {full_name: {branch: sha}};
      tarballs: {"full_name@sha": bytes}; compare: {"full_name": {"base...head": [file dicts]}};
      issues / pulls: {full_name: [dict]}; comments: {"full_name#n": [dict]};
      diffs: {"full_name#n": str}; files: {"full_name@sha:path": str};
      blame: {"full_name@sha:path": [normalized range dict]} (see get_blame)
    """
    _fake_data.clear()
    _fake_data.update(data or {})


def _load_fixture_dir(d: Path) -> dict[str, Any]:
    f = d / "data.json"
    data: dict[str, Any] = json.loads(f.read_text("utf-8")) if f.exists() else {}
    tarballs = dict(data.get("tarballs", {}))
    for t in (d / "tarballs").glob("*.tar.gz") if (d / "tarballs").is_dir() else []:
        name = t.name.removesuffix(".tar.gz").replace("__", "/", 1).replace("__", "@", 1)
        tarballs[name] = t.read_bytes()
    data["tarballs"] = tarballs
    return data


class FakeGitHubClient:
    def __init__(self, installation_id: int = 0, data: dict[str, Any] | None = None):
        self.installation_id = installation_id
        if data is not None:
            self.data = data
        elif _fake_data:
            self.data = _fake_data
        else:
            self.data = _load_fixture_dir(FIXTURE_DIR) if FIXTURE_DIR.is_dir() else {}

    def list_installation_repos(self) -> list[dict]:
        return list(self.data.get("repos", []))

    def list_covered_repos(self) -> list[dict]:
        """What the installation covers, for the gateway's live coverage check. Test data that
        does not mention "repos" means "everything is covered" (fake client only)."""
        if "repos" not in self.data:
            return [{"id": "*", "full_name": "*"}]
        return list(self.data["repos"])

    def get_repo(self, full_name: str) -> dict:
        for r in self.data.get("repos", []):
            if str(r.get("full_name", "")).lower() == full_name.lower():
                return dict(r)
        raise GitHubError("GET", f"/repos/{full_name}", 404, "Not Found")

    def get_default_branch_sha(self, full_name: str, branch: str) -> str:
        try:
            return self.data["branches"][full_name][branch]
        except KeyError:
            path = f"/repos/{full_name}/commits/{branch}"
            raise GitHubError("GET", path, 404, "Not Found") from None

    def download_tarball(self, full_name: str, sha: str) -> bytes:
        try:
            return self.data["tarballs"][f"{full_name}@{sha}"]
        except KeyError:
            path = f"/repos/{full_name}/tarball/{sha}"
            raise GitHubError("GET", path, 404, "Not Found") from None

    def download_tarball_to(self, full_name: str, sha: str, dest: BinaryIO) -> int:
        data = self.download_tarball(full_name, sha)
        dest.write(data)
        return len(data)

    def compare(self, full_name: str, base: str, head: str) -> list[dict]:
        try:
            return list(self.data["compare"][full_name][f"{base}...{head}"])
        except KeyError:
            path = f"/repos/{full_name}/compare/{base}...{head}"
            raise GitHubError("GET", path, 404, "Not Found") from None

    def list_issues(self, full_name: str, since: str | None = None) -> list[dict]:
        raw = self.data.get("issues", {}).get(full_name, [])
        items = [i for i in raw if "pull_request" not in i]
        return [i for i in items if not since or i.get("updated_at", "") >= since]

    def list_pulls(self, full_name: str, since: str | None = None) -> list[dict]:
        items = self.data.get("pulls", {}).get(full_name, [])
        return [p for p in items if not since or p.get("updated_at", "") >= since]

    def list_issue_comments(self, full_name: str, number: int) -> list[dict]:
        return list(self.data.get("comments", {}).get(f"{full_name}#{number}", []))

    def get_pr_diff(self, full_name: str, number: int) -> str:
        return self.data.get("diffs", {}).get(f"{full_name}#{number}", "")

    def get_file_at_sha(self, full_name: str, path: str, sha: str) -> str:
        try:
            return self.data["files"][f"{full_name}@{sha}:{path}"]
        except KeyError:
            p = f"/repos/{full_name}/contents/{path}"
            raise GitHubError("GET", p, 404, "Not Found") from None

    def get_issue(self, full_name: str, number: int) -> dict:
        for i in self.data.get("issues", {}).get(full_name, []):
            if i.get("number") == number and "pull_request" not in i:
                return dict(i)
        raise GitHubError("GET", f"/repos/{full_name}/issues/{number}", 404, "Not Found")

    def get_pull(self, full_name: str, number: int) -> dict:
        for p in self.data.get("pulls", {}).get(full_name, []):
            if p.get("number") == number:
                return dict(p)
        raise GitHubError("GET", f"/repos/{full_name}/pulls/{number}", 404, "Not Found")

    def get_blame(self, full_name: str, sha: str, path: str) -> list[dict]:
        key = f"{full_name}@{sha}:{path}"
        self.blame_calls = getattr(self, "blame_calls", 0) + 1
        try:
            return [dict(r) for r in self.data["blame"][key]]
        except KeyError:
            raise GitHubError("POST", "/graphql", 404, "Not Found") from None


def get_github_client(installation_id: int, scoped_token: str | None = None) -> GitHubClient:
    if fakes_allowed():
        return FakeGitHubClient(installation_id)  # offline: scoped_token is irrelevant
    return HttpGitHubClient(installation_id, token=scoped_token)


def get_public_client() -> GitHubClient:
    """Installation-free, read-only client for public repos (optional GITHUB_PUBLIC_TOKEN)."""
    if fakes_allowed():
        return FakeGitHubClient(0)
    return HttpGitHubClient(0, token=get_settings().github_public_token or None, public=True)


def build_install_url(state: str) -> str | None:
    """Pure URL construction (no network). None if the app slug is not configured."""
    slug = get_settings().github_app_slug
    if not slug:
        return None
    return f"https://github.com/apps/{slug}/installations/new?{urlencode({'state': state})}"
