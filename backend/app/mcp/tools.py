"""Tool definitions. Risk classification lives here and nowhere else.

Every argument that names a repository uses `repo` = "owner/name" only; the gateway resolves it
against the org's connected repositories and derives the installation itself."""
from app.mcp.registry import Tool, register

_REPO = {
    "type": "string",
    # \Z, not $: `$` also matches before a trailing newline.
    "pattern": r"^[A-Za-z0-9_.\-]{1,100}/[A-Za-z0-9_.\-]{1,100}\Z",
    "maxLength": 201,
}
_NUMBER = {"type": "integer", "minimum": 1, "maximum": 10_000_000}
_SHA = {"type": "string", "pattern": r"^[0-9a-fA-F]{7,40}\Z"}
_PATH = {
    "type": "string",
    "minLength": 1,
    "maxLength": 500,
    # No control characters at all (a newline hid `..` from the lookahead), no leading slash,
    # no `.`/`..` segments. The client re-checks segments before building the URL.
    "pattern": r"^(?!/)(?!.*//)(?!(?:.*/)?\.{1,2}(?:/|\Z))[^\x00-\x1f\x7f]+\Z",
}
_SINCE = {"type": "string", "minLength": 10, "maxLength": 40}


def _schema(properties: dict, required: list[str]) -> dict:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


READ_PERMS_CONTENTS = {"contents": "read"}
READ_PERMS_ISSUES = {"issues": "read"}
READ_PERMS_PULLS = {"pull_requests": "read"}

SEARCH_CHUNKS = register(Tool(
    "search_chunks", "read",
    _schema(
        {
            "repo": _REPO,
            "query": {"type": "string", "minLength": 1, "maxLength": 500},
            "k": {"type": "integer", "minimum": 1, "maximum": 10},
            "path_prefix": {"type": "string", "maxLength": 300},
        },
        ["repo", "query"],
    ),
    "search_chunks", {}, "Hybrid search over indexed chunks of one connected repository.",
))
GET_FILE_AT_SHA = register(Tool(
    "get_file_at_sha", "read",
    _schema({"repo": _REPO, "path": _PATH, "sha": _SHA}, ["repo", "path", "sha"]),
    "get_file_at_sha", READ_PERMS_CONTENTS, "Read one file at a commit.",
))
LIST_ISSUES = register(Tool(
    "list_issues", "read", _schema({"repo": _REPO, "since": _SINCE}, ["repo"]),
    "list_issues", READ_PERMS_ISSUES, "List issues (not PRs).",
))
GET_ISSUE = register(Tool(
    "get_issue", "read", _schema({"repo": _REPO, "number": _NUMBER}, ["repo", "number"]),
    "get_issue", READ_PERMS_ISSUES, "Get one issue.",
))
LIST_PULLS = register(Tool(
    "list_pulls", "read", _schema({"repo": _REPO, "since": _SINCE}, ["repo"]),
    "list_pulls", READ_PERMS_PULLS, "List pull requests.",
))
GET_PULL = register(Tool(
    "get_pull", "read", _schema({"repo": _REPO, "number": _NUMBER}, ["repo", "number"]),
    "get_pull", READ_PERMS_PULLS, "Get one pull request.",
))
GET_PR_DIFF = register(Tool(
    "get_pr_diff", "read", _schema({"repo": _REPO, "number": _NUMBER}, ["repo", "number"]),
    "get_pr_diff", READ_PERMS_PULLS, "Unified diff of a pull request.",
))

POST_PR_COMMENT = register(Tool(
    "post_pr_comment", "write",
    _schema(
        {
            "repo": _REPO,
            "number": _NUMBER,
            "body": {"type": "string", "minLength": 1, "maxLength": 8000},
        },
        ["repo", "number", "body"],
    ),
    "post_pr_comment", {"pull_requests": "write"}, "Post a comment on a pull request.",
))
CREATE_ISSUE = register(Tool(
    "create_issue", "write",
    _schema(
        {
            "repo": _REPO,
            "title": {"type": "string", "minLength": 1, "maxLength": 256},
            "body": {"type": "string", "maxLength": 8000},
            "labels": {
                "type": "array",
                "maxItems": 5,
                "items": {"type": "string", "minLength": 1, "maxLength": 50},
            },
        },
        ["repo", "title", "body"],
    ),
    "create_issue", {"issues": "write"}, "Open a new issue.",
))
