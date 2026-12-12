"""Symbol-aware chunking (tree-sitter) with line-window fallback, plus file skip rules.

Line numbers are 1-based and inclusive. Chunks never overlap except for the deliberate
overlap between consecutive fallback windows.
"""
from __future__ import annotations

import posixpath
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from app.config import get_settings

MAX_CHUNK_LINES = 200
MAX_CHUNK_CHARS = 6000
CONTAINER_SPLIT_LINES = 40  # classes/impls longer than this are split into methods
WINDOW_LINES = 60
WINDOW_OVERLAP = 10


@dataclass
class Chunk:
    text: str
    symbol: str | None
    start_line: int
    end_line: int
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class ChunkResult:
    chunks: list[Chunk]
    parse_error: bool = False  # syntax errors / parser crash (chunks still returned)


# ------------------------------------------------------------------ skip rules

SKIP_DIRS = frozenset(
    {"node_modules", "dist", "build", ".git", "vendor", ".next", "__pycache__", ".venv", "venv",
     ".tox", ".mypy_cache", ".pytest_cache", ".ruff_cache"}
)
LOCKFILE_NAMES = frozenset(
    {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "cargo.lock", "go.sum",
     "gemfile.lock", "uv.lock", "pipfile.lock", "composer.lock", "bun.lockb", "podfile.lock",
     "npm-shrinkwrap.json", "mix.lock", "flake.lock", "pubspec.lock"}
)
BINARY_EXTS = frozenset(
    {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".webp", ".svg", ".tiff", ".psd",
     ".woff", ".woff2", ".ttf", ".otf", ".eot",
     ".zip", ".gz", ".tgz", ".tar", ".bz2", ".xz", ".7z", ".rar", ".jar", ".war",
     ".pdf", ".mp3", ".mp4", ".mov", ".avi", ".wav", ".ogg", ".webm",
     ".pyc", ".pyo", ".so", ".dll", ".dylib", ".exe", ".class", ".o", ".a", ".bin", ".wasm",
     ".sqlite", ".db", ".parquet", ".pickle", ".pkl"}
)


def decode_text(data: bytes) -> str | None:
    """UTF-8 text, or None if the data looks binary (NUL byte / undecodable)."""
    if b"\x00" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def should_skip(path: str, size: int, content: bytes | str | None = None) -> str | None:
    """Return a reason string if the file must not be indexed, else None."""
    parts = path.replace("\\", "/").split("/")
    name = parts[-1].lower()
    if any(p in SKIP_DIRS for p in parts[:-1]):
        return "ignored-dir"
    if name in LOCKFILE_NAMES or name.endswith(".lock"):
        return "lockfile"
    if name.endswith((".min.js", ".min.css", ".min.mjs", ".bundle.js")) or name.endswith(".map"):
        return "minified"
    if posixpath.splitext(name)[1] in BINARY_EXTS:
        return "binary-ext"
    if size > get_settings().ingest_max_file_bytes:
        return "too-large"
    if content is not None:
        if isinstance(content, bytes):
            if len(content) > get_settings().ingest_max_file_bytes:
                return "too-large"
            if decode_text(content) is None:
                return "binary"
        elif "\x00" in content:
            return "binary"
    return None


# ---------------------------------------------------------------- file classes

DOC_EXTS = frozenset({".md", ".markdown", ".rst", ".txt", ".adoc"})

_EXT_LANG = {
    ".py": "python",
    ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".ts": "typescript", ".mts": "typescript", ".cts": "typescript",
    ".tsx": "tsx",
    ".go": "go",
    ".java": "java",
    ".rs": "rust",
    ".rb": "ruby",
}


def source_type_for(path: str) -> str:
    return "doc" if posixpath.splitext(path.lower())[1] in DOC_EXTS else "code"


def language_for(path: str) -> str | None:
    return _EXT_LANG.get(posixpath.splitext(path.lower())[1])


# ----------------------------------------------------------------- lang specs

@dataclass(frozen=True)
class _Spec:
    loader: Callable[[], Any]
    funcs: frozenset[str]
    containers: frozenset[str]
    leaves: frozenset[str] = frozenset()
    wrappers: frozenset[str] = frozenset()
    lexical: frozenset[str] = frozenset()
    comments: frozenset[str] = frozenset({"comment"})


def _ts_loader(which: str) -> Callable[[], Any]:
    def load():
        import tree_sitter_typescript as m

        return getattr(m, which)()

    return load


def _simple_loader(module: str) -> Callable[[], Any]:
    def load():
        import importlib

        return importlib.import_module(module).language()

    return load


_JS_FUNCS = frozenset(
    {"function_declaration", "generator_function_declaration", "method_definition"}
)
_JS_LEX = frozenset({"lexical_declaration", "variable_declaration"})
_JS_WRAP = frozenset({"export_statement"})

_SPECS: dict[str, _Spec] = {
    "python": _Spec(
        _simple_loader("tree_sitter_python"),
        funcs=frozenset({"function_definition"}),
        containers=frozenset({"class_definition"}),
        wrappers=frozenset({"decorated_definition"}),
    ),
    "javascript": _Spec(
        _simple_loader("tree_sitter_javascript"),
        funcs=_JS_FUNCS,
        containers=frozenset({"class_declaration"}),
        wrappers=_JS_WRAP,
        lexical=_JS_LEX,
    ),
    "typescript": _Spec(
        _ts_loader("language_typescript"),
        funcs=_JS_FUNCS,
        containers=frozenset({"class_declaration", "abstract_class_declaration"}),
        leaves=frozenset({"interface_declaration", "type_alias_declaration", "enum_declaration"}),
        wrappers=_JS_WRAP,
        lexical=_JS_LEX,
    ),
    "tsx": _Spec(
        _ts_loader("language_tsx"),
        funcs=_JS_FUNCS,
        containers=frozenset({"class_declaration", "abstract_class_declaration"}),
        leaves=frozenset({"interface_declaration", "type_alias_declaration", "enum_declaration"}),
        wrappers=_JS_WRAP,
        lexical=_JS_LEX,
    ),
    "go": _Spec(
        _simple_loader("tree_sitter_go"),
        funcs=frozenset({"function_declaration", "method_declaration"}),
        containers=frozenset(),
        leaves=frozenset({"type_declaration"}),
    ),
    "java": _Spec(
        _simple_loader("tree_sitter_java"),
        funcs=frozenset({"method_declaration", "constructor_declaration"}),
        containers=frozenset({"class_declaration", "interface_declaration", "record_declaration"}),
        leaves=frozenset({"enum_declaration", "annotation_type_declaration"}),
        comments=frozenset({"line_comment", "block_comment"}),
    ),
    "rust": _Spec(
        _simple_loader("tree_sitter_rust"),
        funcs=frozenset({"function_item"}),
        containers=frozenset({"impl_item", "trait_item", "mod_item"}),
        leaves=frozenset({"struct_item", "enum_item", "type_item", "union_item"}),
        comments=frozenset({"line_comment", "block_comment", "attribute_item"}),
    ),
    "ruby": _Spec(
        _simple_loader("tree_sitter_ruby"),
        funcs=frozenset({"method", "singleton_method"}),
        containers=frozenset({"class", "module"}),
    ),
}
_JS_ARROWS = frozenset({"arrow_function", "function_expression", "function", "generator_function"})
_BODY_TYPES = frozenset(
    {"block", "class_body", "interface_body", "declaration_list", "body_statement"}
)


@lru_cache(maxsize=None)
def _parser(lang: str):
    from tree_sitter import Language, Parser

    return Parser(Language(_SPECS[lang].loader()))


# ------------------------------------------------------------- tree helpers

def _start(n) -> int:
    return n.start_point[0]


def _end(n) -> int:
    r, c = n.end_point
    return r - 1 if c == 0 and r > n.start_point[0] else r


def _txt(n) -> str:
    return n.text.decode("utf-8", errors="replace")


@dataclass
class _Def:
    outer: Any
    inner: Any
    kind: str  # func | container | leaf
    name: str | None


def _name_of(inner, spec: _Spec, lang: str) -> str | None:
    t = inner.type
    if lang == "go":
        if t == "type_declaration":
            for c in inner.children:
                if c.type == "type_spec":
                    n = c.child_by_field_name("name")
                    return _txt(n) if n else None
            return None
        if t == "method_declaration":
            name = inner.child_by_field_name("name")
            recv = inner.child_by_field_name("receiver")
            rt = None
            if recv is not None:
                stack = [recv]
                while stack:
                    x = stack.pop()
                    if x.type == "type_identifier":
                        rt = _txt(x)
                        break
                    stack.extend(reversed(x.children))
            if name is None:
                return None
            return f"{rt}.{_txt(name)}" if rt else _txt(name)
    if t == "impl_item":
        ty = inner.child_by_field_name("type")
        return _txt(ty).split("<")[0] if ty is not None else None
    n = inner.child_by_field_name("name")
    return _txt(n) if n is not None else None


def _classify(node, spec: _Spec, lang: str) -> _Def | None:
    inner = node
    if node.type in spec.wrappers:
        inner = node.child_by_field_name("declaration") or node.child_by_field_name("definition")
        if inner is None:
            for c in node.children:
                if c.type in spec.funcs | spec.containers | spec.leaves | spec.lexical:
                    inner = c
                    break
        if inner is None:
            return None
    t = inner.type
    if t in spec.lexical:
        for decl in inner.children:
            if decl.type == "variable_declarator":
                val = decl.child_by_field_name("value")
                if val is not None and val.type in _JS_ARROWS:
                    nm = decl.child_by_field_name("name")
                    return _Def(node, inner, "func", _txt(nm) if nm is not None else None)
        return None
    if t in spec.funcs:
        kind = "func"
    elif t in spec.containers:
        kind = "container"
    elif t in spec.leaves:
        kind = "leaf"
    else:
        return None
    return _Def(node, inner, kind, _name_of(inner, spec, lang))


def _body_children(inner) -> list | None:
    body = inner.child_by_field_name("body")
    if body is None:
        body = next((c for c in inner.children if c.type in _BODY_TYPES), None)
    if body is None:
        return None
    return [c for c in body.children if c.is_named]


# ------------------------------------------------------------------ windowing

def _window_chunks(
    lines: list[str], s: int, e: int, symbol: str | None,
    size: int = WINDOW_LINES, overlap: int = WINDOW_OVERLAP, max_chars: int = MAX_CHUNK_CHARS,
) -> list[Chunk]:
    out: list[Chunk] = []
    cur = s
    while cur <= e:
        end = min(cur + size - 1, e)
        while end > cur and sum(len(x) + 1 for x in lines[cur - 1:end]) > max_chars:
            end -= 1
        text = "\n".join(lines[cur - 1:end])
        if text.strip():
            out.append(Chunk(text, symbol, cur, end))
        if end >= e:
            break
        cur = max(end - overlap + 1, cur + 1)
    return out


def _too_big(lines: list[str], s: int, e: int) -> bool:
    if e - s + 1 > MAX_CHUNK_LINES:
        return True
    return sum(len(x) + 1 for x in lines[s - 1:e]) > MAX_CHUNK_CHARS


def _emit(lines: list[str], s: int, e: int, symbol: str | None, out: list[Chunk]) -> None:
    """s/e 1-based inclusive. Falls back to windows if oversize."""
    if e < s:
        return
    if _too_big(lines, s, e):
        out.extend(_window_chunks(lines, s, e, symbol))
        return
    text = "\n".join(lines[s - 1:e])
    if text.strip():
        out.append(Chunk(text, symbol, s, e))


# ---------------------------------------------------------------------- walker

class _Walker:
    def __init__(self, lines: list[str], spec: _Spec, lang: str, out: list[Chunk]):
        self.lines, self.spec, self.lang, self.out = lines, spec, lang, out

    def walk(self, children: list, prefix: str | None, header_start: int | None = None) -> None:
        """children: sibling nodes. header_start: 0-based row where the enclosing container
        starts; the first emitted piece is extended up to it so the class header is kept."""
        run: list = []
        first = True

        def flush_run(upto_row: int | None = None) -> None:
            nonlocal first, run
            if not run:
                return
            s = _start(run[0]) + 1
            if first and header_start is not None:
                s = header_start + 1
            _emit(self.lines, s, _end(run[-1]) + 1, prefix, self.out)
            first = False
            run = []

        for node in children:
            d = _classify(node, self.spec, self.lang)
            if d is None:
                run.append(node)
                continue
            start_row = _start(d.outer)
            # pull directly-adjacent leading comments/attributes into the definition
            while run and run[-1].type in self.spec.comments and start_row - _end(run[-1]) <= 1:
                start_row = _start(run.pop())
            flush_run()
            if first and header_start is not None and start_row > header_start:
                _emit(self.lines, header_start + 1, start_row, prefix, self.out)
            first = False
            self.definition(d, start_row, prefix)
        flush_run()

    def definition(self, d: _Def, start_row: int, prefix: str | None) -> None:
        sym = ".".join(p for p in (prefix, d.name) if p) or None
        s, e = start_row + 1, _end(d.outer) + 1
        if d.kind == "container":
            members = _body_children(d.inner)
            has_defs = bool(members) and any(
                _classify(m, self.spec, self.lang) for m in members
            )
            if has_defs and (e - s + 1 > CONTAINER_SPLIT_LINES or _too_big(self.lines, s, e)):
                self.walk(members, sym, header_start=start_row)
                return
        _emit(self.lines, s, e, sym, self.out)


# ------------------------------------------------------------------ public API

def _split_lines(content: str) -> list[str]:
    return [ln[:-1] if ln.endswith("\r") else ln for ln in content.split("\n")]


def window_chunks(
    content: str, size: int = WINDOW_LINES, overlap: int = WINDOW_OVERLAP
) -> list[Chunk]:
    lines = _split_lines(content)
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines:
        return []
    return _window_chunks(lines, 1, len(lines), None, size, overlap)


def chunk_file_ex(path: str, content: str) -> ChunkResult:
    lang = language_for(path)
    if lang is None:
        return ChunkResult(window_chunks(content))
    lines = _split_lines(content)
    try:
        tree = _parser(lang).parse(content.encode("utf-8"))
        out: list[Chunk] = []
        children = [c for c in tree.root_node.children if c.is_named]
        _Walker(lines, _SPECS[lang], lang, out).walk(children, None)
        for c in out:
            c.meta = {"language": lang}
        return ChunkResult(out, parse_error=bool(tree.root_node.has_error))
    except Exception:  # noqa: BLE001 - grammar/runtime problem: degrade to windows, flag it
        chunks = window_chunks(content)
        return ChunkResult(chunks, parse_error=True)


def chunk_file(path: str, content: str) -> list[Chunk]:
    return chunk_file_ex(path, content).chunks
