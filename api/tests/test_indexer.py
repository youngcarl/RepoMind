"""Security boundaries, line-level provenance, multilingual ranking and graph tests."""

import io
import json
import stat
import zipfile

import pytest
from repomind.indexer import (
    MAX_ARCHIVE_BYTES,
    MAX_FILE_BYTES,
    MAX_FILES,
    build_index,
    ingest,
    is_complex_python,
    is_safe_path,
    is_sensitive,
    search,
)


def bundle(files: dict, compression=zipfile.ZIP_DEFLATED) -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=compression) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return stream.getvalue()


def test_ingest_normalizes_utf8_lf_and_wrapper_in_memory():
    archive = bundle(
        {
            "orbit-main/": "",
            "orbit-main/src/订单.py": "\ufeff# 订单\r\nok = True\r",
            "orbit-main/src/__init__.py": "",
            "orbit-main/src/README.md": "no trailing LF",
        }
    )
    assert ingest(archive) == {
        "src/订单.py": "# 订单\nok = True\n",
        "src/__init__.py": "",
        "src/README.md": "no trailing LF",
    }


@pytest.mark.parametrize(
    "files",
    [
        {"src/api.py": "ok"},
        {"pkg/__init__.py": "", "pkg/mod.py": "pass"},
        {"main.py": "pass"},
        {"lib/foo.js": "42", "web/foo.ts": "42"},
    ],
)
def test_ingest_does_not_strip_packages(files):
    assert ingest(bundle(files)) == files


@pytest.mark.parametrize(
    "bad",
    [
        "../bad.py",
        "src/../../bad.py",
        "C:/bad.py",
        "/absolute.py",
        r"..\evil.py",
        "src/./file.py",
        "src//a.py",
        "src/a.py:ads",
        "src/\u202ea.py",
        "src/\uff0e\uff0e/a.py",
        "src/COM1.py",
        "aux.json",
        "src/a.py.",
        "src/a.py ",
        "a" * 220 + ".py",
    ],
)
def test_ingest_rejects_unsafe_names_even_when_good_file_exists(bad):
    assert not is_safe_path(bad)
    with pytest.raises(ValueError, match="路径"):
        ingest(bundle({bad: "pass", "good.py": "pass"}))


@pytest.mark.parametrize(
    "files",
    [
        {"A.py": "pass", "a.py": "pass"},
        {"a.py": "pass", "a.py/b.py": "pass"},
        {"é.py": "pass", "e\u0301.py": "pass"},
    ],
)
def test_ingest_rejects_non_portable_collisions(files):
    with pytest.raises(ValueError, match="路径"):
        ingest(bundle(files))


def test_ingest_rejects_symlinks():
    link = zipfile.ZipInfo("link.py")
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    with pytest.raises(ValueError, match="链接"):
        ingest(bundle({link: "outside.py", "src.py": "pass"}))


def test_ingest_filters_generated_hidden_and_unsafe_text():
    data = {
        "src/api.py": "pass",
        ".env": "stuff",
        ".github/actions/a.yml": "run: hello",
        "aws-credentials.json": "{}",
        "src/secrets.py": "key = 'raw'",
        "package-lock.json": "huge",
        "src/production.toml": "data",
        "vendor/module.go": "hello",
        "node_modules/react/index.js": "React",
        "src/response.py": "def foo():\n    return '\x00'",
        "raw.bin": b"\xff",
        "bad_encoding.py": b"\xc3",
        "generated.min.js": "alert(0)",
        "long.js": "x" * 3000,
        "copy.py": "ignored\u202e",
        ".git/config": "private URL",
        "secretary.py": "API_KEY = 'fictional_secret'",
    }
    assert ingest(bundle(data)) == {"src/api.py": "pass"}


@pytest.mark.parametrize(
    "text",
    [
        "password = 'abc'",
        "TOKEN: supersecret",
        '{"apiKey":"fake_value"}',
        "api_key = 'foo'",
        "credentials = 'db://guest:bad@local/'",
        "-----BEGIN RSA PRIVATE KEY-----",
        "-----BEGIN OPENSSH PRIVATE KEY-----",
        "ghp_" + "x" * 36,
        "sk-" + "x" * 36,
        "AKIA" + "A" * 16,
        "Bearer " + "x" * 18,
    ],
)
def test_known_sensitive_patterns_skip_whole_file_without_leaking(text):
    assert is_sensitive(text)
    with pytest.raises(ValueError, match="UTF-8") as exc:
        ingest(bundle({"settings.py": text}))
    assert text not in str(exc.value)


def test_bounded_upload_sizes_and_counts():
    with pytest.raises(ValueError, match="8 MiB"):
        ingest(b"x" * (MAX_ARCHIVE_BYTES + 1))
    with pytest.raises(ValueError, match="128 KiB"):
        ingest(bundle({"big.py": "a" * (MAX_FILE_BYTES + 1)}))
    with pytest.raises(ValueError, match="压缩比"):
        ingest(bundle({"compress.py": "\n" * 100000}))
    with pytest.raises(ValueError, match="300"):
        ingest(bundle({f"f{i}.py": "x" for i in range(MAX_FILES + 1)}))
    with pytest.raises(ValueError, match="2 MiB"):
        ingest(
            bundle({f"f{i}.py": ("a" * 1023 + "\n") * 128 for i in range(17)}, zipfile.ZIP_STORED)
        )
    with pytest.raises(ValueError, match="80,000"):
        ingest(bundle({"blank.py": "\n" * 80001}, zipfile.ZIP_STORED))


def test_rejects_corrupt_unsupported_and_empty_input():
    with pytest.raises(ValueError, match="损坏"):
        ingest(b"PK fake zip")
    with pytest.raises(ValueError, match="损坏"):
        ingest(bundle({"x.py": "original"}, zipfile.ZIP_STORED).replace(b"original", b"modified"))
    with pytest.raises(ValueError, match="压缩方式"):
        ingest(bundle({"x.py": "foo"}, zipfile.ZIP_BZIP2))
    with pytest.raises(ValueError, match="UTF-8"):
        ingest(bundle({"only.png": b"X"}))


def test_python_ast_never_executes_imports_or_calls_and_preserves_decorators():
    files = {
        "app/__init__.py": "",
        "app/ledger.py": "raise Exception('must not run')\n\nclass Ledger:\n"
        "    @staticmethod\n    async def refunded_cents(x):\n        return x\n",
        "app/router.py": "from .ledger import Ledger\n",
        "app/usage.py": "from app import ledger\n",
        "test_api.py": "import app.router as r\n",
        "draft.py": "def incomplete(:\n    invalid draft\n",
    }
    index = build_index(files)
    assert index["symbols"] == 2
    pairs = {(e["source"], e["target"]) for e in index["edges"]}
    assert ("app/router.py", "app/ledger.py") in pairs
    assert ("app/usage.py", "app/ledger.py") in pairs
    assert ("test_api.py", "app/router.py") in pairs
    results = search(files, index, "Ledger.refunded_cents")
    assert results[0] == {
        "path": "app/ledger.py",
        "symbol": "Ledger.refunded_cents",
        "start": 4,
        "end": 6,
        "snippet": "    @staticmethod\n    async def refunded_cents(x):\n        return x",
    }
    assert search(files, index, "incomplete")[0]["path"] == "draft.py"


def test_python_relative_and_src_import_resolution():
    files = {
        "src/core/nested/pay.py": "from ..storage import commit\n",
        "src/core/storage.py": "def commit(): pass\n",
        "tests/test_pay.py": "from core.nested.pay import checkout\n",
    }
    assert build_index(files)["edges"] == [
        {"source": "src/core/nested/pay.py", "target": "src/core/storage.py"},
        {"source": "tests/test_pay.py", "target": "src/core/nested/pay.py"},
    ]


def test_javascript_typescript_edges_and_camel_case():
    files = {
        "src/Main.tsx": 'import { post } from "./api";\nconst app = () => post();',
        "src/api/index.ts": 'export { post } from "./cart.js";\n',
        "src/api/cart.ts": "export async function submitOrder() {\n  return 42;\n}",
        "test/run.js": "const main = require('../src/Main');\n// import './ignored';",
        "test/ignored.js": "const irrelevant = true;",
    }
    index = build_index(files)
    assert index["edges"] == [
        {"source": "src/Main.tsx", "target": "src/api/index.ts"},
        {"source": "src/api/index.ts", "target": "src/api/cart.ts"},
        {"source": "test/run.js", "target": "src/Main.tsx"},
    ]
    assert search(files, index, "submit_order")[0]["symbol"] == "submitOrder"


def test_multilingual_bm25_and_graph_one_hop_without_term_overlap():
    files = {
        "billing.py": "def calculate_discount(cents):\n    return cents // 10",
        "tests/test_service.py": "import billing\n\ndef test_zero(): pass",
        "tests/test_other.py": "import tests.test_service",
        "notes.md": "订单状态只读",
        "account.py": "def signIn(email): return None",
    }
    index = json.loads(json.dumps(build_index(files)))
    refs = search(files, index, "促销优惠")
    assert [r["path"] for r in refs] == ["billing.py", "tests/test_service.py"]
    assert search(files, index, "登录")[0]["symbol"] == "signIn"
    assert search(files, index, "状态只读")[0]["path"] == "notes.md"
    assert search(files, index, "nosuchsymbol") == []
    assert search(files, index, "   ") == []
    assert search(files, index, "billing", 0) == []
    assert len(search(files, index, "billing", 1)) == 1


def test_exact_line_provenance_stable_order_and_limit():
    body = "\n".join(f"token_{i} = calculate_total({i})" for i in range(900))
    files = {"src/code.py": body, "overview.md": "# Overview\n", "empty.py": ""}
    index = build_index(files)
    assert index == build_index(dict(reversed(files.items())))
    assert "calculate_total(22)" not in json.dumps(index)
    refs = search(files, index, "calculate_total", 100)
    assert len(refs) == 20
    for ref in refs:
        assert ref["snippet"] == "\n".join(body.splitlines()[ref["start"] - 1 : ref["end"]])
        assert 1 <= ref["start"] <= ref["end"] < ref["start"] + 28


@pytest.mark.parametrize(
    "expression",
    [
        "result = (" + "1 +\n" * 650 + "1)",
        "ready = (" + "not\n" * 800 + "False)",
        "tree = " + "[" * 128 + "]" * 128,
    ],
)
def test_pathological_python_remains_searchable_without_parsing(expression):
    assert is_complex_python(expression)
    files = {"maths.py": "def compute():\n    pass\n" + expression}
    index = build_index(files)
    assert index["symbols"] == 0
    assert search(files, index, "compute")[0]["path"] == "maths.py"


def test_multiline_python_comments_and_literals_are_not_nesting():
    source = "# " + "(" * 1000 + "\nmessage = '" + "]" * 1000 + "'\n"
    assert not is_complex_python(source)
    assert not is_complex_python("x += 1\n" * 1200)


def test_exact_symbol_beats_importing_tests_and_module_header():
    files = {
        "service.py": "def refund_amount(transaction):\n    return transaction.amount",
        "tests/test_refunds.py": "from service import refund_amount\n"
        "def test_refunds():\n    assert refund_amount(42)",
        "other.py": "def pay_amount(transaction):\n    return transaction.total",
    }
    index = build_index(files)
    results = search(files, index, "refund_amount")
    assert results[0]["symbol"] == "refund_amount"
    assert "tests/test_refunds.py" in {r["path"] for r in results[:3]}


def test_empty_file_has_metadata_but_no_unverifiable_refs():
    files = {"empty.py": ""}
    index = build_index(files)
    assert index["files"] == [{"path": "empty.py", "lines": 0, "language": "Python"}]
    assert search(files, index, "empty") == []
