import pytest

from app.config import get_settings
from app.services import chunking
from app.services.chunking import chunk_file, should_skip, source_type_for


def spans(chunks):
    return [(c.symbol, c.start_line, c.end_line) for c in chunks]


def test_python_symbols_and_lines():
    src = (
        "import os\n"            # 1
        "X = 1\n"                # 2
        "\n"                     # 3
        "@dec\n"                 # 4
        "def f(a):\n"            # 5
        "    return 1\n"         # 6
        "\n"                     # 7
        "class A:\n"             # 8
        "    def m(self):\n"     # 9
        "        pass\n"         # 10
    )
    got = chunk_file("a.py", src)
    assert spans(got) == [(None, 1, 2), ("f", 4, 6), ("A", 8, 10)]
    assert got[1].text == "@dec\ndef f(a):\n    return 1"


def test_python_big_class_split_into_methods_with_header():
    methods = "".join(f"    def m{i}(self):\n        return {i}\n" for i in range(25))
    src = "class A:\n    x = 1\n\n" + methods  # 3 header lines then 2 lines per method
    got = chunk_file("a.py", src)
    assert spans(got)[0] == ("A", 1, 2)
    assert spans(got)[1] == ("A.m0", 4, 5)
    assert spans(got)[-1] == ("A.m24", 52, 53)
    assert len(got) == 26
    lines = src.split("\n")
    for c in got:
        assert c.text == "\n".join(lines[c.start_line - 1:c.end_line])


def test_typescript_and_tsx():
    src = (
        "export class A { m() {} }\n"
        "export const f = () => 1;\n"
        "export default function g() {}\n"
        "interface I { x: number }\n"
    )
    assert spans(chunk_file("a.ts", src)) == [("A", 1, 1), ("f", 2, 2), ("g", 3, 3), ("I", 4, 4)]
    tsx = "export function App() {\n  return <div/>;\n}\n"
    assert spans(chunk_file("a.tsx", tsx)) == [("App", 1, 3)]


def test_javascript_arrow_and_class_methods():
    body = "".join(f"  m{i}() {{\n    return {i};\n  }}\n" for i in range(15))
    src = "const h = function () {};\nclass K {\n" + body + "}\n"
    got = chunk_file("a.js", src)
    assert spans(got)[0] == ("h", 1, 1)
    assert spans(got)[1] == ("K", 2, 2)
    assert spans(got)[2] == ("K.m0", 3, 5)
    assert len(got) == 17


def test_go():
    src = (
        "package x\n\nimport \"a\"\n\n"
        "type T struct{}\n\n"
        "func (t *T) M() {}\n\n"
        "func F() {}\n"
    )
    assert spans(chunk_file("a.go", src)) == [
        (None, 1, 3), ("T", 5, 5), ("T.M", 7, 7), ("F", 9, 9),
    ]


def test_java_class_with_methods():
    fields = "".join(f"  int f{i};\n" for i in range(3))
    methods = "".join(f"  void m{i}() {{\n    int a = {i};\n  }}\n" for i in range(15))
    src = "package a;\n\nclass A {\n" + fields + methods + "}\n"
    got = chunk_file("A.java", src)
    assert spans(got)[0] == (None, 1, 1)
    assert spans(got)[1] == ("A", 3, 6)  # header: class line + fields
    assert spans(got)[2] == ("A.m0", 7, 9)
    assert len(got) == 17


def test_rust():
    src = "use a;\n\n/// doc\nfn g() {}\n\nimpl S {\n    fn f(&self) {}\n}\n"
    assert spans(chunk_file("a.rs", src)) == [(None, 1, 1), ("g", 3, 4), ("S", 6, 8)]


def test_ruby_module_class_method():
    methods = "".join(f"    def m{i}\n      {i}\n    end\n" for i in range(15))
    src = "require 'x'\nmodule M\n  class B\n" + methods + "  end\nend\n"
    got = chunk_file("a.rb", src)
    assert spans(got)[0] == (None, 1, 1)
    syms = [c.symbol for c in got]
    assert "M.B.m0" in syms and "M.B.m14" in syms
    m0 = next(c for c in got if c.symbol == "M.B.m0")
    assert (m0.start_line, m0.end_line) == (4, 6)


def test_fallback_windows_line_ranges():
    content = "\n".join(f"line{i}" for i in range(1, 131))  # 130 lines
    got = chunk_file("notes.md", content)
    assert [(c.start_line, c.end_line) for c in got] == [(1, 60), (51, 110), (101, 130)]
    assert got[1].text.split("\n")[0] == "line51"
    assert all(c.symbol is None for c in got)


def test_empty_and_blank_files():
    assert chunk_file("a.py", "") == []
    assert chunk_file("a.md", "\n\n") == []


def test_oversize_function_falls_back_to_windows():
    body = "".join(f"    x{i} = {i}\n" for i in range(450))
    src = "def big():\n" + body
    got = chunk_file("a.py", src)
    assert len(got) > 1
    assert all(c.symbol == "big" for c in got)
    assert got[0].start_line == 1 and got[-1].end_line == 451
    assert all(c.end_line - c.start_line + 1 <= 200 for c in got)


def test_oversize_by_chars():
    src = "def f():\n    s = '" + "x" * 20000 + "'\n    return s\n"
    got = chunk_file("a.py", src)
    assert len(got) >= 1
    assert all(len(c.text) <= 6000 or c.start_line == c.end_line for c in got)


def test_syntax_error_still_chunks():
    res = chunking.chunk_file_ex("a.py", "def f(:\n  pass\n\ndef g():\n    return 1\n")
    assert res.parse_error is True
    assert res.chunks


def test_source_type():
    assert source_type_for("README.md") == "doc"
    assert source_type_for("docs/a.rst") == "doc"
    assert source_type_for("notes.txt") == "doc"
    assert source_type_for("a.py") == "code"
    assert source_type_for("conf.yaml") == "code"


@pytest.mark.parametrize(
    "path",
    [
        "package-lock.json", "web/yarn.lock", "pnpm-lock.yaml", "poetry.lock", "Cargo.lock",
        "go.sum", "Gemfile.lock", "uv.lock",
        "node_modules/x/index.js", "a/dist/x.js", "build/out.js", ".git/config",
        "vendor/lib.go", ".next/cache.js", "pkg/__pycache__/a.pyc", "static/app.min.js",
        "logo.png", "f.woff2", "a.zip", "x.tar.gz",
    ],
)
def test_skip_paths(path):
    assert should_skip(path, 10, b"text") is not None


def test_skip_content_and_size():
    assert should_skip("a.py", 5, b"ab\x00cd") == "binary"
    assert should_skip("a.py", 5, b"\xff\xfe\xfa") == "binary"
    big = get_settings().ingest_max_file_bytes + 1
    assert should_skip("a.py", big, None) == "too-large"
    assert should_skip("src/app.py", 5, b"print(1)") is None
    assert should_skip("src/builder.py", 5, b"x") is None  # 'build' only matches whole dir names


@pytest.mark.parametrize(
    "path",
    [
        "api/foo_pb2.py", "api/foo_pb2_grpc.py", "pkg/x.pb.go", "types/index.d.ts",
        "tests/__snapshots__/a.snap", "docs/ui-reference/page.html", "tests/fixtures/data.py",
        "testdata/a.go",
    ],
)
def test_skip_generated_and_vendored(path):
    assert should_skip(path, 10, b"x = 1\n") is not None


def test_skip_generated_header_and_large_data():
    assert should_skip("a.py", 30, b"# DO NOT EDIT\nx = 1\n") == "generated-header"
    assert should_skip("a.go", 40, b"// Code generated by protoc. DO NOT EDIT.\n") is not None
    assert should_skip("data.json", 200_000, None) == "large-data"


@pytest.mark.parametrize(
    "path,body",
    [
        ("src/app.py", b"def f():\n    return 1\n"),
        ("src/generator.py", b"def generate():\n    pass\n"),  # 'generat' in name only
        ("package.json", b"{}"),
        ("src/types.ts", b"export type A = string\n"),
        ("docs/architecture.md", b"# Arch\n"),
        ("tests/test_a.py", b"def test_a():\n    pass\n"),
        ("src/late.py", b"x = 1\n\n\n\n\n\n\n# generated later by hand do not edit\n"),
    ],
)
def test_normal_source_not_skipped(path, body):
    assert should_skip(path, len(body), body) is None
