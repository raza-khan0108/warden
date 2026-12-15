"""Symbol graph: modules, imports and definitions extracted with tree-sitter.

Built lazily from `documents.content` (source_type='code') and stored in `symbol_graph`, one
snapshot per repository, tagged with the `repositories.last_indexed_sha` it was built for.
Every query/insert is scoped by org_id AND repository_id. Parse problems never raise.

Row conventions
- module:     name = path
- import:     name = import spec as written; metadata.internal = True and target = repo path
              when it resolves to a file in the repo, else metadata.internal = False and
              target = external package name (no internal edge)
- definition: name = (qualified) symbol name, start_line/end_line 1-based inclusive
"""

from __future__ import annotations

import logging
import posixpath
import uuid
import zlib
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from app.models import Document, Repository, SymbolGraph
from app.services.chunking import _parser, language_for

log = logging.getLogger(__name__)

MAX_FILE_CHARS = 300_000  # bigger files get a module row only
MAX_FILES = 5000
MAX_NODES_PER_FILE = 50_000  # tree walk bound
FULL_LANGS = frozenset({"python", "javascript", "typescript", "tsx"})
JS_EXTS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts")


class NotIndexedError(Exception):
    """The repository has no last_indexed_sha yet."""


@dataclass
class Row:
    path: str
    kind: str
    name: str
    target: str | None = None
    start_line: int | None = None
    end_line: int | None = None
    meta: dict[str, Any] = field(default_factory=dict)


# ----------------------------------------------------------------- tree helpers


def _txt(n) -> str:
    return n.text.decode("utf-8", errors="replace")


def _lines(n) -> tuple[int, int]:
    s = n.start_point[0] + 1
    r, c = n.end_point
    e = r if c == 0 and r > n.start_point[0] else r + 1
    return s, max(e, s)


def _walk(root):
    """Iterative pre-order walk, bounded."""
    stack = [root]
    seen = 0
    while stack and seen < MAX_NODES_PER_FILE:
        n = stack.pop()
        seen += 1
        yield n
        stack.extend(reversed(n.children))


# ------------------------------------------------------------- python extraction


@dataclass
class _PyImport:
    level: int  # 0 = absolute
    module: str  # dotted, may be ""
    names: list[str]  # imported names for `from x import a, b` (empty for `import x`)
    line: int


def _py_dotted(n) -> str:
    return _txt(n).replace(" ", "")


def _py_imports(root) -> list[_PyImport]:
    out: list[_PyImport] = []
    for n in _walk(root):
        t = n.type
        if t == "import_statement":
            for c in n.named_children:
                tgt = c.child_by_field_name("name") if c.type == "aliased_import" else c
                if tgt is not None and tgt.type == "dotted_name":
                    out.append(_PyImport(0, _py_dotted(tgt), [], n.start_point[0] + 1))
        elif t == "import_from_statement":
            mod = n.child_by_field_name("module_name")
            level, module = 0, ""
            if mod is not None:
                if mod.type == "relative_import":
                    raw = _txt(mod)
                    level = len(raw) - len(raw.lstrip("."))
                    module = raw.lstrip(".")
                else:
                    module = _py_dotted(mod)
            names: list[str] = []
            for c in n.children_by_field_name("name"):
                tgt = c.child_by_field_name("name") if c.type == "aliased_import" else c
                if tgt is not None:
                    names.append(_txt(tgt))
            out.append(_PyImport(level, module, names, n.start_point[0] + 1))
    return out


def _py_defs(root) -> list[Row]:
    rows: list[Row] = []

    def visit(children, prefix: str | None) -> None:
        for node in children:
            inner = node
            if node.type == "decorated_definition":
                inner = node.child_by_field_name("definition") or node
            if inner.type not in ("class_definition", "function_definition"):
                continue
            nm = inner.child_by_field_name("name")
            if nm is None:
                continue
            name = f"{prefix}.{_txt(nm)}" if prefix else _txt(nm)
            s, e = _lines(node)
            is_class = inner.type == "class_definition"
            rows.append(
                Row(
                    "",
                    "definition",
                    name,
                    None,
                    s,
                    e,
                    {"type": "class" if is_class else "function"},
                )
            )
            if is_class:
                body = inner.child_by_field_name("body")
                if body is not None:
                    visit(body.named_children, name)

    visit(root.named_children, None)
    return rows


def _py_module_keys(path: str) -> list[str]:
    """Dotted names a python file can be imported as (full path, then shorter suffixes)."""
    p = path[:-3] if path.endswith(".py") else path
    parts = p.split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    if not parts:
        return []
    keys = [".".join(parts)]
    for i in range(1, len(parts)):
        suffix = parts[i:]
        if len(suffix) >= 2 or len(parts) == 1:
            keys.append(".".join(suffix))
    return keys


class _PyResolver:
    def __init__(self, paths: set[str]):
        self.paths = paths
        self.by_key: dict[str, str] = {}
        # shorter paths win ties so `app/x.py` beats `vendor/app/x.py`
        for p in sorted((p for p in paths if p.endswith(".py")), key=lambda x: (x.count("/"), x)):
            for k in _py_module_keys(p):
                self.by_key.setdefault(k, p)

    def module(self, dotted: str) -> str | None:
        return self.by_key.get(dotted) if dotted else None

    def resolve(self, path: str, imp: _PyImport) -> list[tuple[str, str | None]]:
        """-> [(spec text, internal target path or None)] for one import statement."""
        if imp.level:
            pkg = posixpath.dirname(path)
            for _ in range(imp.level - 1):
                pkg = posixpath.dirname(pkg)
            base = pkg.replace("/", ".") if pkg else ""
            full = ".".join(x for x in (base, imp.module) if x)
            spec = "." * imp.level + imp.module
            return self._from(path, spec, full, imp.names, relative=True, pkg_dir=pkg)
        if imp.names:
            return self._from(path, imp.module, imp.module, imp.names, relative=False)
        tgt = self.module(imp.module)
        if tgt == path:
            tgt = None
        return [(imp.module, tgt)]

    def _from(self, path, spec, full, names, relative, pkg_dir=""):
        res: list[tuple[str, str | None]] = []
        if relative:
            base_file = self._rel_file(pkg_dir, spec.lstrip("."))
            for nm in names:
                sub = self._rel_file(pkg_dir, ".".join(x for x in (spec.lstrip("."), nm) if x))
                tgt = sub or base_file
                res.append((spec, tgt if tgt != path else None))
            if not names:
                res.append((spec, base_file if base_file != path else None))
            return res
        base = self.module(full)
        for nm in names:
            tgt = self.module(f"{full}.{nm}") or base
            res.append((spec, tgt if tgt != path else None))
        return res

    def _rel_file(self, pkg_dir: str, dotted: str) -> str | None:
        rel = dotted.replace(".", "/") if dotted else ""
        base = posixpath.join(pkg_dir, rel) if rel else pkg_dir
        for cand in (f"{base}.py", posixpath.join(base, "__init__.py")):
            if cand in self.paths:
                return cand
        return None


# --------------------------------------------------------------- JS/TS extraction

_JS_DEF_TYPES = {
    "function_declaration": "function",
    "generator_function_declaration": "function",
    "class_declaration": "class",
    "abstract_class_declaration": "class",
    "interface_declaration": "interface",
    "type_alias_declaration": "type",
    "enum_declaration": "enum",
}
_JS_ARROWS = frozenset({"arrow_function", "function_expression", "function", "generator_function"})


def _js_string(n) -> str | None:
    if n is None or n.type != "string":
        return None
    s = _txt(n)
    return s[1:-1] if len(s) >= 2 and s[0] in "\"'" else None


def _js_specs(root) -> list[tuple[str, int]]:
    out: list[tuple[str, int]] = []
    for n in _walk(root):
        t = n.type
        if t in ("import_statement", "export_statement"):
            spec = _js_string(n.child_by_field_name("source"))
            if spec:
                out.append((spec, n.start_point[0] + 1))
        elif t == "call_expression":
            fn = n.child_by_field_name("function")
            args = n.child_by_field_name("arguments")
            if fn is not None and args is not None and _txt(fn) in ("require", "import"):
                first = next(iter(args.named_children), None)
                spec = _js_string(first)
                if spec:
                    out.append((spec, n.start_point[0] + 1))
    return out


def _js_defs(root) -> list[Row]:
    rows: list[Row] = []

    def add(node, name: str, typ: str) -> None:
        s, e = _lines(node)
        rows.append(Row("", "definition", name, None, s, e, {"type": typ}))

    def visit(children, prefix: str | None) -> None:
        for node in children:
            inner = node
            if node.type == "export_statement":
                inner = node.child_by_field_name("declaration") or node
            t = inner.type
            if t in _JS_DEF_TYPES:
                nm = inner.child_by_field_name("name")
                if nm is None:
                    continue
                name = f"{prefix}.{_txt(nm)}" if prefix else _txt(nm)
                add(node, name, _JS_DEF_TYPES[t])
                if _JS_DEF_TYPES[t] == "class":
                    body = inner.child_by_field_name("body")
                    if body is not None:
                        for m in body.named_children:
                            if m.type == "method_definition":
                                mn = m.child_by_field_name("name")
                                if mn is not None:
                                    add(m, f"{name}.{_txt(mn)}", "method")
            elif t in ("lexical_declaration", "variable_declaration"):
                for d in inner.named_children:
                    if d.type != "variable_declarator":
                        continue
                    val = d.child_by_field_name("value")
                    nm = d.child_by_field_name("name")
                    if val is not None and nm is not None and val.type in _JS_ARROWS:
                        add(node, _txt(nm), "function")

    visit(root.named_children, None)
    return rows


class _JsResolver:
    def __init__(self, paths: set[str]):
        self.paths = paths
        self.top_dirs = sorted({p.split("/")[0] for p in paths if "/" in p})

    def _try(self, base: str) -> str | None:
        cands = [base]
        stem, ext = posixpath.splitext(base)
        if ext in (".js", ".jsx", ".mjs", ".cjs"):  # TS ESM style `./x.js` -> x.ts
            cands += [stem + e for e in (".ts", ".tsx")]
        cands += [base + e for e in JS_EXTS]
        cands += [posixpath.join(base, "index" + e) for e in JS_EXTS]
        for c in cands:
            if c in self.paths:
                return c
        return None

    def resolve(self, path: str, spec: str) -> tuple[str | None, str]:
        """-> (internal path or None, external package name)."""
        if spec.startswith("."):
            base = posixpath.normpath(posixpath.join(posixpath.dirname(path), spec))
            if base.startswith(".."):
                return None, spec
            return self._try(base), spec
        if spec.startswith("@/") or spec.startswith("~/"):
            rest = spec[2:]
            for prefix in (
                "",
                "src/",
                *(f"{d}/" for d in self.top_dirs),
                *(f"{d}/src/" for d in self.top_dirs),
            ):
                hit = self._try(prefix + rest)
                if hit:
                    return hit, spec
            return None, spec
        parts = spec.split("/")
        pkg = "/".join(parts[:2]) if spec.startswith("@") and len(parts) > 1 else parts[0]
        return None, pkg


# ------------------------------------------------------------------ build rows


def extract_file(path: str, content: str, py: _PyResolver, js: _JsResolver) -> list[Row]:
    lang = language_for(path)
    rows = [Row(path, "module", path, None, None, None, {"language": lang or "other"})]
    if lang not in FULL_LANGS or len(content) > MAX_FILE_CHARS:
        if lang in FULL_LANGS:
            rows[0].meta["skipped"] = "too-large"
        return rows
    try:
        tree = _parser(lang).parse(content.encode("utf-8"))
        root = tree.root_node
        if lang == "python":
            for imp in _py_imports(root):
                for spec, tgt in py.resolve(path, imp):
                    rows.append(
                        _import_row(
                            path, spec, tgt, imp.line, external=spec.lstrip(".").split(".")[0]
                        )
                    )
            defs = _py_defs(root)
        else:
            for spec, line in _js_specs(root):
                tgt, ext = js.resolve(path, spec)
                rows.append(_import_row(path, spec, tgt, line, external=ext))
            defs = _js_defs(root)
        for d in defs:
            d.path = path
        rows.extend(defs)
        if root.has_error:
            rows[0].meta["parse_error"] = True
    except Exception as exc:  # noqa: BLE001 - never crash the build on one file
        log.warning("symbol extraction failed (%s)", type(exc).__name__)
        rows[0].meta["parse_error"] = True
    return rows


def _import_row(path: str, spec: str, tgt: str | None, line: int, external: str) -> Row:
    if tgt:
        return Row(path, "import", spec, tgt, line, line, {"internal": True})
    return Row(path, "import", spec, external, line, line, {"internal": False})


def build_rows(files: dict[str, str]) -> list[Row]:
    """Pure: {path: content} -> ordered symbol rows (deterministic)."""
    paths = set(files)
    py, js = _PyResolver(paths), _JsResolver(paths)
    out: list[Row] = []
    for p in sorted(files):
        out.extend(extract_file(p, files[p], py, js))
    return out


# ------------------------------------------------------------------ persistence


def graph_sha(db: Session, org_id: uuid.UUID, repository_id: uuid.UUID) -> str | None:
    return db.scalar(
        select(SymbolGraph.commit_sha)
        .where(SymbolGraph.org_id == org_id, SymbolGraph.repository_id == repository_id)
        .limit(1)
    )


def ensure_graph(db: Session, org_id: uuid.UUID, repo: Repository) -> str:
    """Make sure the stored graph matches repo.last_indexed_sha; rebuild if not. Returns the sha."""
    sha = repo.last_indexed_sha
    if not sha or repo.org_id != org_id:
        raise NotIndexedError("repository has not been indexed yet")
    if graph_sha(db, org_id, repo.id) == sha:
        return sha
    # Serialize concurrent rebuilds of the same repo; lock is released at commit/rollback.
    db.execute(
        text("SELECT pg_advisory_xact_lock(:k)"),
        {"k": zlib.crc32(f"symbol_graph:{repo.id}".encode())},
    )
    if graph_sha(db, org_id, repo.id) == sha:
        db.commit()
        return sha
    docs = db.execute(
        select(Document.path, Document.content)
        .where(
            Document.org_id == org_id,
            Document.repository_id == repo.id,
            Document.source_type == "code",
            Document.content.is_not(None),
        )
        .order_by(Document.path)
        .limit(MAX_FILES)
    ).all()
    rows = build_rows({p: c for p, c in docs})
    try:
        db.execute(
            delete(SymbolGraph).where(
                SymbolGraph.org_id == org_id, SymbolGraph.repository_id == repo.id
            )
        )
        db.add_all(
            SymbolGraph(
                org_id=org_id,
                repository_id=repo.id,
                commit_sha=sha,
                path=r.path,
                kind=r.kind,
                name=r.name,
                target=r.target,
                start_line=r.start_line,
                end_line=r.end_line,
                meta=r.meta,
            )
            for r in rows
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return sha


def count_rows(db: Session, org_id: uuid.UUID, repository_id: uuid.UUID) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(SymbolGraph)
            .where(SymbolGraph.org_id == org_id, SymbolGraph.repository_id == repository_id)
        )
        or 0
    )
