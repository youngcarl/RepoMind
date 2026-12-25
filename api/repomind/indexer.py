"""Bounded, model-free indexing of untrusted source snapshots; never imports their code."""

from __future__ import annotations

import ast
import io
import math
import posixpath
import re
import stat
import struct
import tokenize
import unicodedata
import warnings
import zipfile
import zlib
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import PurePosixPath

MAX_ARCHIVE_BYTES = 8 * 1024 * 1024
MAX_SOURCE_BYTES = 2 * 1024 * 1024
MAX_FILE_BYTES = 128 * 1024
MAX_FILES = 300
MAX_IMPORTS_PER_FILE = 32
MAX_PATH = 220
_MAX_ENTRIES = 4096
_MAX_LINE = 2048
_MAX_LINES = 80000
_LANGUAGES = {
    ".py": "Python",
    ".pyi": "Python",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".mjs": "JavaScript",
    ".cjs": "JavaScript",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".mts": "TypeScript",
    ".cts": "TypeScript",
    ".java": "Java",
    ".go": "Go",
    ".rs": "Rust",
    ".cs": "C#",
    ".kt": "Kotlin",
    ".c": "C",
    ".h": "C",
    ".cpp": "C++",
    ".hpp": "C++",
    ".rb": "Ruby",
    ".php": "PHP",
    ".scala": "Scala",
    ".swift": "Swift",
    ".vue": "Vue",
    ".svelte": "Svelte",
    ".html": "HTML",
    ".css": "CSS",
    ".scss": "SCSS",
    ".sql": "SQL",
    ".proto": "Protobuf",
    ".md": "Markdown",
    ".rst": "reStructuredText",
    ".toml": "TOML",
    ".json": "JSON",
    ".yml": "YAML",
    ".yaml": "YAML",
}
_SKIP_DIRS = {
    "__macosx",
    "__pycache__",
    "dist",
    "build",
    "out",
    "target",
    "vendor",
    "node_modules",
    "venv",
    "env",
    "site-packages",
    "coverage",
    "third_party",
    "generated",
    "fixtures-private",
}
_SKIP_FILES = {"package-lock.json", "pnpm-lock.yaml", "composer.lock", "uv.lock"}
_RESERVED = re.compile(r"(?:aux|con|prn|nul|com[1-9]|lpt[1-9])(?:\..*)?", re.IGNORECASE)
_SENSITIVE_NAME = re.compile(
    r"(?:^|[-_. ])(?:credentials?|secrets?|passwords?|private[-_]?key|api[-_]?key|"
    r"id_(?:rsa|dsa|ed25519)|service[-_]?account|tokens?|keystore|kubeconfig|"
    r"production|prod|local|env)(?:$|[-_. ])",
    re.IGNORECASE,
)
_SENSITIVE_TEXT = re.compile(
    r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|"
    r"(?:gh[pousr]_|github_pat_|sk-(?:proj-|ant-)?|xox[baprs]-)[\w-]{12,}|"
    r"(?:AKIA|ASIA)[A-Z0-9]{16}|AIza[\w-]{30,}|eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}|"
    r"\bBearer[ \t]+[\w.+/=-]{10,}|://[^\s/:]{1,100}:[^\s/@]{1,150}@|"
    r"""(?i:(?:password|passwd|pwd|api[_-]?key|access[_-]?key|private[_-]?key|token|secret)"""
    r"""["']?[ \t]*[:=][ \t]*(?:["'][^"'\n]+["']|[a-z0-9_+./!-]{6,}[ \t]*$))""",
    re.MULTILINE,
)
_BAD_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028-\u202e\u2066-\u2069]")


class _RejectedArchive(ValueError):
    """An expected, client-safe ZIP policy error."""


def _canonical_path(path: str) -> str:
    """Reject ambiguous names even though extraction takes place only in memory."""
    path = unicodedata.normalize("NFC", path)
    if (
        not path
        or len(path) > MAX_PATH
        or any(unicodedata.category(ch).startswith("C") for ch in path)
    ):
        raise _RejectedArchive("压缩包路径无效或过长。")
    for part in path.split("/"):
        portable = unicodedata.normalize("NFKC", part)
        if (
            not portable
            or portable.endswith((".", " "))
            or portable.startswith(" ")
            or _RESERVED.fullmatch(portable)
            or re.search(r'[\\/:*?"<>|]', portable)
        ):
            raise _RejectedArchive("压缩包包含不安全或有歧义的路径。")
    return path


def is_safe_path(path: str) -> bool:
    """Reject unpatchable paths, ignored trees and recognizable secret filenames."""
    try:
        if _canonical_path(path) != path:
            return False
    except ValueError:
        return False
    parts = path.casefold().split("/")
    return (
        all(
            not p.startswith((".", "-"))
            and p not in _SKIP_DIRS
            and not _SENSITIVE_NAME.search(p)
            and re.fullmatch(r"[\w.@+ ,()\[\]$-]+", p)
            for p in parts
        )
        and parts[-1] not in _SKIP_FILES
        and not parts[-1].endswith((".min.css", ".min.js", ".bundle.js"))
    )


def has_unsafe_controls(text: str) -> bool:
    """Reject control and direction overrides that can disguise stored text."""
    return bool(_BAD_CONTROLS.search(text))


def is_sensitive(text: str) -> bool:
    """Best-effort screening, not a guarantee that arbitrary code is public."""
    return bool(_SENSITIVE_TEXT.search(text))


def _source_entries(archive: zipfile.ZipFile) -> Iterator[tuple[str, str]]:
    entries = archive.infolist()
    if len(entries) > _MAX_ENTRIES or sum(e.file_size for e in entries) > 64 * 1024**2:
        raise _RejectedArchive("ZIP 文件条目过多或展开体积过大。")
    seen: set[str] = set()
    for entry in entries:
        path = _canonical_path(entry.orig_filename.removesuffix("/"))
        key = path.casefold()
        if key in seen:
            raise _RejectedArchive("压缩包中有重复路径（不区分大小写）。")
        seen.add(key)
        filetype = stat.S_IFMT(entry.external_attr >> 16)
        if filetype not in (0, stat.S_IFREG, stat.S_IFDIR) or entry.flag_bits & 1:
            raise _RejectedArchive("压缩包包含链接、特殊文件或加密内容。")
        if (
            entry.is_dir()
            or not is_safe_path(path)
            or PurePosixPath(path).suffix.lower() not in _LANGUAGES
        ):
            continue
        if (
            entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
            or entry.file_size > MAX_FILE_BYTES
            or entry.file_size > max(32768, entry.compress_size * 200)
        ):
            raise _RejectedArchive("源码单文件超过 128 KiB、压缩比过高或压缩方式不支持。")
        with archive.open(entry) as handle:
            raw = handle.read(MAX_FILE_BYTES + 1)
        if len(raw) != entry.file_size:
            raise _RejectedArchive("ZIP 条目长度不匹配。")
        try:
            source = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
        except UnicodeDecodeError:
            continue
        if (
            has_unsafe_controls(source)
            or is_sensitive(source)
            or any(len(line) > _MAX_LINE for line in source.split("\n"))
        ):
            continue
        yield path, source


def ingest(data: bytes) -> dict[str, str]:
    """Load a bounded UTF-8 source subset. Never touch the filesystem."""
    if not 0 < len(data) <= MAX_ARCHIVE_BYTES:
        raise _RejectedArchive("请上传不超过 8 MiB 的非空 ZIP 文件。")
    # Preflight before ZipFile allocates a ZipInfo per central-directory record.
    if data.count(b"PK\x01\x02") > _MAX_ENTRIES:
        raise _RejectedArchive("ZIP 文件条目过多。")
    files: dict[str, str] = {}
    volume = lines = 0
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for path, content in _source_entries(archive):
                volume += len(content.encode())
                lines += len(content.splitlines())
                if len(files) >= MAX_FILES or volume > MAX_SOURCE_BYTES or lines > _MAX_LINES:
                    raise _RejectedArchive("源码限 300 个文件、2 MiB、80,000 行。")
                files[path] = content
    except _RejectedArchive:
        raise
    except (
        zipfile.BadZipFile,
        zipfile.LargeZipFile,
        OSError,
        RuntimeError,
        EOFError,
        zlib.error,
        ValueError,
        OverflowError,
        struct.error,
    ) as exc:
        raise _RejectedArchive("ZIP 文件损坏或格式不受支持。") from exc
    if not files or not any(text.strip() for text in files.values()):
        raise _RejectedArchive("没有符合要求的 UTF-8 源码，敏感或生成文件已跳过。")
    root = next(iter(files)).split("/", 1)[0]
    if (
        root.lower() not in {"src", "app", "lib", "tests", "test", "api", "web", "docs", "packages"}
        and f"{root}/__init__.py" not in files
        and all(p.startswith(root + "/") for p in files)
    ):
        files = {p[len(root) + 1 :]: s for p, s in files.items()}
    normalized = {p.casefold() for p in files}
    for path in normalized:
        if any(str(parent) in normalized for parent in PurePosixPath(path).parents):
            raise _RejectedArchive("源码路径存在文件与文件夹重名。")
    return dict(sorted(files.items()))


_JS_DEF = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:async\s+)?"
    r"(?:function\s*\*?|class|type|enum|interface|const|let)\s+([\w$]+)"
)
# A relative string is meaningful only in a module position, never on its own.
_JS_TOKEN = re.compile(
    r"(?P<comment>//[^\n]*|/\*[\s\S]*?(?:\*/|\Z)|<!--[\s\S]*?(?:-->|\Z))"
    r"""|(?P<string>"(?:\\[\s\S]|[^"\\\n])*"?|'(?:\\[\s\S]|[^'\\\n])*'?|"""
    r"`(?:\\[\s\S]|[^`\\])*`?)"
    r"|[\w$]+|\S"
)
_JS_EXTENSIONS = (
    ".ts",
    ".tsx",
    ".mts",
    ".cts",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".vue",
    ".svelte",
    ".d.ts",
    ".json",
)
_TS_SUBSTITUTIONS = {
    ".js": (".ts", ".tsx", ".d.ts"),
    ".jsx": (".tsx", ".d.ts"),
    ".mjs": (".mts", ".d.mts"),
    ".cjs": (".cts", ".d.cts"),
}
_Definition = tuple[int, int, str]


_classic_limit = ContextVar("classic_complexity_limit", default=False)


@contextmanager
def classic_index():
    """Replay pre-wide-table artifacts with their original strict 512-op cap."""
    token = _classic_limit.set(True)
    try:
        yield
    finally:
        _classic_limit.reset(token)


def _bounded_table(tokens, operators):
    """Only a single simple assignment to a wide list/dict/set may exceed 512.

    A comma inside a call or a nested container does not reset the element
    budget. Depth, statement length, nested conditionals and full-file token
    limits are independent. Never skip parsing, compilation or the risk gate.
    """
    if operators > 4096 or len(tokens) < 4 or tokens[0].type != tokenize.NAME:
        return False
    if tokens[1].string != "=" or tokens[2].string not in ("[", "{"):
        return False
    depth = 1
    cost = branches = 0
    for t in tokens[3:-1]:
        if t.type == tokenize.NAME and t.string in {"not", "if", "await", "lambda", "for"}:
            branches += 1
            cost += 1
        if t.type == tokenize.OP:
            if depth == 1 and t.string == ",":
                cost = 0
                continue
            depth += int(t.string in ("(", "[", "{")) - int(t.string in (")", "]", "}"))
            cost += 1
        if depth < 1 or cost > 128 or branches > 128:
            return False
    return depth == 1 and tokens[-1].string == {"[": "]", "{": "}"}[tokens[2].string]


def is_complex_python(text: str) -> bool:
    """Keep excessively deep expressions away from the AST parser and compiler."""
    depth = operators = 0
    cap = 512 if _classic_limit.get() else 4096
    line = []
    try:
        for count, tok in enumerate(tokenize.generate_tokens(io.StringIO(text).readline), 1):
            if count > 60000:
                return True
            if tok.type == tokenize.NEWLINE:
                if operators > 512 and not _bounded_table(line, operators):
                    return True
                operators = 0
                line.clear()
            elif tok.type not in {
                tokenize.NL,
                tokenize.INDENT,
                tokenize.DEDENT,
                tokenize.COMMENT,
                tokenize.ENDMARKER,
            }:
                line.append(tok)
            if tok.type == tokenize.OP:
                depth += int(tok.string in ("(", "[", "{")) - int(tok.string in (")", "]", "}"))
                operators += 1
            elif tok.type == tokenize.NAME and tok.string in {"not", "await", "if", "lambda"}:
                operators += 1
            if depth > 120 or operators > cap:
                return True
        if operators > 512:
            return True
    except (
        SyntaxError,
        tokenize.TokenError,
        UnicodeError,
        ValueError,
        OverflowError,
        RecursionError,
    ):
        return True
    return False


def _python_symbols(path: str, text: str, sources: set[str]) -> tuple[list[_Definition], set[str]]:
    defs: list[_Definition] = []
    deps: set[str] = set()
    if is_complex_python(text):
        return defs, deps
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            tree = ast.parse(text)
    except (SyntaxError, RecursionError, ValueError, OverflowError):
        # A work-in-progress file remains searchable as plain text.
        return defs, deps

    def lookup(relative: str) -> str | None:
        for suffix in ("/__init__.py", ".py", "/__init__.pyi", ".pyi"):
            if relative + suffix in sources:
                return relative + suffix
        return None

    def resolve(module: str, level: int = 0) -> str | None:
        relative = module.replace(".", "/")
        if level:
            parts = path.split("/")
            if level >= len(parts):
                return None
            return lookup("/".join(parts[:-level] + [relative]).rstrip("/"))
        return lookup(relative) or lookup("src/" + relative)

    def imported_from(node: ast.ImportFrom) -> None:
        # A named submodule is a direct import, not an edge to every parent.
        # For attributes and wildcard imports, keep the exporting module/package.
        name = node.module or ""
        base = resolve(name, node.level)
        if base and not base.endswith(("/__init__.py", "/__init__.pyi")):
            deps.add(base)
            return
        for alias in node.names:
            target = None
            if alias.name != "*":
                if base:
                    # Never mix root/pkg and src/pkg once a package is located.
                    target = lookup(posixpath.dirname(base) + "/" + alias.name)
                else:
                    submodule = f"{name}.{alias.name}" if name else alias.name
                    target = resolve(submodule, node.level)
            if direct := target or base:
                deps.add(direct)

    stack: list[tuple[ast.AST, str]] = [(tree, "")]
    while stack:
        node, scope = stack.pop()
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            scope = (scope + "." + node.name if scope else node.name)[-140:]
            start = node.decorator_list[0].lineno if node.decorator_list else node.lineno
            defs.append((start, node.end_lineno or node.lineno, scope))
        elif isinstance(node, ast.Import):
            for name in node.names:
                if target := resolve(name.name):
                    deps.add(target)
        elif isinstance(node, ast.ImportFrom):
            imported_from(node)
        stack.extend((child, scope) for child in ast.iter_child_nodes(node))
    return defs, deps


def _js_lex(lines: list[str]) -> tuple[list[str], list[str]]:
    source = "\n".join(lines)
    visible = list(source)
    tokens = []
    for match in _JS_TOKEN.finditer(source):
        text = match[0]
        if match.lastgroup:
            visible[match.start() : match.end()] = ["\n" if c == "\n" else " " for c in text]
        if match.lastgroup != "comment":
            tokens.append(text)
    return "".join(visible).split("\n"), tokens


def _js_imports(tokens: list[str]) -> Iterator[str]:
    # Bound lookahead even for unfinished/malformed declarations.
    size = len(tokens)
    for i, kw in enumerate(tokens):
        if kw not in {"import", "export", "require"} or i + 1 >= size:
            continue
        if i and tokens[i - 1] == ".":
            continue
        head = tokens[i + 1]
        literal = ""
        if kw in {"require", "import"} and head == "(":
            if i + 3 < size and tokens[i + 3] in {")", ","}:
                literal = tokens[i + 2]
        elif kw == "import" and head[0] in "'\"":
            literal = head
        elif kw == "import" or (kw == "export" and head in {"type", "*", "{"}):
            for j in range(i + 1, min(size - 1, i + 513)):
                if tokens[j] in {";", "=", "(", ")", ".", "import", "export"}:
                    break
                if tokens[j] == "from" and tokens[j + 1][0] in "'\"":
                    literal = tokens[j + 1]
                    break
        if (
            len(literal) >= 3
            and literal[0] in "'\"`"
            and literal[-1] == literal[0]
            and "\\" not in literal
            and "${" not in literal
            and "\n" not in literal
        ):
            spec = literal[1:-1]
            if spec.startswith(("./", "../")) or spec in (".", ".."):
                yield spec


def _js_resolve(path: str, ref: str, sources: set[str]) -> str | None:
    base = posixpath.normpath(posixpath.join(posixpath.dirname(path), ref))
    if base == ".." or base.startswith("../"):
        return None
    if base in sources:
        return base
    stem, ext = posixpath.splitext(base)
    for replacement in _TS_SUBSTITUTIONS.get(ext, ()):
        if stem + replacement in sources:
            return stem + replacement
    for prefix in (base, "index" if base == "." else base + "/index"):
        for suffix in _JS_EXTENSIONS:
            if prefix + suffix in sources:
                return prefix + suffix
    return None


def _js_symbols(
    path: str, lines: list[str], sources: set[str]
) -> tuple[list[_Definition], set[str]]:
    visible, tokens = _js_lex(lines)
    names = [(i, match[1]) for i, line in enumerate(visible, 1) if (match := _JS_DEF.match(line))]
    ends = [i - 1 for i, _ in names[1:]] + [len(lines)]
    defs = [(i, end, name[:140]) for (i, name), end in zip(names, ends)]
    deps = {target for ref in _js_imports(tokens) if (target := _js_resolve(path, ref, sources))}
    return defs, deps


def _chunks(lines: list[str], defs: list[_Definition]) -> Iterator[tuple[int, int, str]]:
    """Disjoint line spans; decorators and class methods retain qualified names."""
    pending = sorted(defs, key=lambda d: (d[0], -d[1]), reverse=True)
    active: list[_Definition] = []
    start = 1
    size = 0
    current = ""
    for i, line in enumerate(lines, 1):
        while active and active[-1][1] < i:
            active.pop()
        while pending and pending[-1][0] == i:
            active.append(pending.pop())
        scope = active[-1][2] if active else ""
        if i > start and (scope != current or i - start >= 28 or size + len(line) > 1400):
            yield start, i - 1, current
            start = i
            size = 0
        current = scope
        size += len(line) + 1
    if lines:
        yield start, len(lines), current


_WORDS = re.compile(r"[A-Za-z][a-zA-Z_0-9]*|\d[\d_]*|[\u3400-\u9fff]+")
_PARTS = re.compile(r"[A-Z]+(?=[A-Z][a-z]|[^A-Za-z]|$)|[A-Z]?[a-z]+|\d+")
_STOP = {
    "a",
    "an",
    "the",
    "is",
    "to",
    "and",
    "as",
    "or",
    "for",
    "in",
    "of",
    "with",
    "on",
    "if",
    "import",
    "from",
    "return",
    "var",
    "let",
    "def",
    "class",
    "self",
    "this",
    "function",
    "const",
    "export",
    "new",
    "py",
    "js",
    "ts",
    "src",
    "jsx",
    "tsx",
}
_CONCEPTS = {
    "订单": "order orders",
    "结算": "checkout pricing",
    "价格": "price pricing",
    "优惠": "discount coupon promotion pricing",
    "折扣": "discount pricing",
    "退款": "refund refunds refunded",
    "退货": "refund return",
    "支付": "payment pay",
    "商品": "product item",
    "购物车": "cart",
    "库存": "stock inventory",
    "用户": "user account",
    "登录": "login signin auth",
    "认证": "auth authentication",
    "权限": "permission role auth",
    "注册": "register signup",
    "测试": "test tests",
    "缓存": "cache",
    "搜索": "search",
    "查询": "query search",
    "接口": "api route",
    "数据库": "database db",
    "配置": "config settings",
    "日志": "log logger",
    "异常": "exception error",
    "验证": "verify validate",
    "校验": "validate check",
    "重试": "retry",
    "超时": "timeout",
    "上传": "upload",
    "导出": "export download",
    "状态": "state status",
    "金额": "amount cents",
    "收据": "receipt receipts",
    "计价": "quote pricing",
    "邮件": "mail email",
    "通知": "notify notification",
    "运费": "shipping freight",
}


def _tokens(text: str) -> Iterator[str]:
    for word in _WORDS.findall(text):
        if word[0] >= "\u3400":
            if len(word) == 1:
                yield word
            else:
                for i in range(len(word) - 1):
                    yield word[i : i + 2]
            continue
        if word[0].isdigit():
            yield word.replace("_", "")[:64]
            continue
        lower = word.lower().strip("_")
        if 0 < len(lower) <= 64 and lower not in _STOP:
            yield lower
        for part in _PARTS.findall(word):
            sub = part.lower()
            if sub != lower and sub not in _STOP and len(sub) <= 64:
                yield sub


def _terms(text: str) -> dict[str, int]:
    return dict(Counter(_tokens(text)).most_common(160))


def build_index(files: dict[str, str]) -> dict:
    """Create a JSON-serializable lexical index; store offsets instead of source snippets."""
    metadata: list[dict] = []
    edges: list[dict] = []
    chunks: list[dict] = []
    symbols = 0
    sources = set(files)
    for path in sorted(files):
        text = files[path]
        language = _LANGUAGES.get(PurePosixPath(path).suffix.lower(), "Text")
        lines = text.splitlines()
        metadata.append({"path": path, "lines": len(lines), "language": language})
        if language == "Python":
            defs, deps = _python_symbols(path, text, sources)
        elif language in {"JavaScript", "TypeScript", "Vue", "Svelte"}:
            defs, deps = _js_symbols(path, lines, sources)
        else:
            defs, deps = [], set()
        symbols += len(defs)
        if symbols > 6000:
            raise ValueError("代码符号数量超出单仓库限制（6,000）。")
        for target in sorted(deps - {path})[:MAX_IMPORTS_PER_FILE]:
            edges.append({"source": path, "target": target})
        for start, end, name in _chunks(lines, defs):
            body = "\n".join(lines[start - 1 : end])
            if not body.strip():
                continue
            terms = _terms(body)
            chunks.append(
                {
                    "path": path,
                    "start": start,
                    "end": end,
                    "symbol": name or PurePosixPath(path).name,
                    "terms": terms,
                    "length": sum(terms.values()),
                }
            )
            if len(chunks) > 10000:
                raise ValueError("代码分片过多，请缩小上传范围。")
    return {"files": metadata, "symbols": symbols, "edges": edges, "chunks": chunks}


def _query_weights(query: str) -> dict[str, float]:
    terms = {t: 0.35 if t.isdigit() else 1.0 for t in _tokens(query)}
    known: set[str] = set()
    for zh, en in _CONCEPTS.items():
        if zh in query:
            known.add(zh)
            for synonym in en.split():
                terms.setdefault(synonym, 0.85 if query.count(zh) == 1 else 1.1)
    if known:
        for word in terms:
            if word[0] >= "\u3400" and word not in known:
                terms[word] *= 0.5
    return dict(list(terms.items())[:96])


class _Scorer:
    """Single scoring path. Only selected spans allocate term-level diagnostics."""

    def __init__(self, chunks: list[dict], query: str, body_only: bool):
        self.body_only = body_only
        self.needle = query.casefold()
        self.literal = dict.fromkeys(_tokens(query))
        self.terms = (
            {t: 0.35 if t.isdigit() else 1.0 for t in list(self.literal)[:96]}
            if body_only
            else _query_weights(query)
        )
        n = len(chunks)
        self.average = max(1.0, sum(c["length"] for c in chunks) / max(1, n))
        frequency: Counter = Counter()
        self.fields = []
        for chunk in chunks:
            path = set() if body_only else set(_tokens(chunk["path"]))
            symbol = set() if body_only else set(_tokens(chunk["symbol"]))
            self.fields.append((path, symbol))
            frequency.update((path | symbol | chunk["terms"].keys()) & self.terms.keys())
        # Term order follows the query, never the interpreter's randomized set iteration.
        self.idf = {
            t: math.log(1 + (n - frequency[t] + 0.5) / (frequency[t] + 0.5))
            for t in self.terms
            if t in frequency
        }

    def direct(self, i: int, chunk: dict, details: dict | None = None) -> float:
        path, symbol = self.fields[i]
        tf = chunk["terms"]
        norm = 1.2 * (0.25 + 0.75 * chunk["length"] / self.average)
        score = 0.0
        matches = [] if details is not None else None
        for term, rarity in self.idf.items():
            count = tf.get(term, 0)
            in_symbol, in_path = term in symbol, term in path
            if not (count or in_symbol or in_path):
                continue
            body = count * 2.2 / (count + norm)
            bonus = 1.25 if in_symbol else 0.55 * in_path
            part = self.terms[term] * rarity * (body + bonus)
            score += part
            if matches is not None:
                fields = [
                    name
                    for name, hit in (("body", count), ("symbol", in_symbol), ("path", in_path))
                    if hit
                ]
                matches.append(
                    dict(
                        term=term,
                        fields=fields,
                        contribution=part,
                        expanded=term not in self.literal,
                    )
                )

        multiplier = 1.0
        exact = False
        if not self.body_only:
            if chunk["symbol"] == PurePosixPath(chunk["path"]).name:
                score *= 0.64
                multiplier *= 0.64
            if "tests" in path or "test" in path:
                if not {"tests", "test"}.intersection(self.terms):
                    penalty = 0.57
                else:
                    penalty = 0.70 if len(self.terms) > 5 else 1.0
                score *= penalty
                multiplier *= penalty
            exact = self.needle in (
                chunk["symbol"].casefold(),
                chunk["path"].casefold(),
                chunk["symbol"].casefold().rsplit(".", 1)[-1],
            )
            if exact:
                score += 6

        if details is not None and matches is not None:
            matches.sort(key=lambda row: -row["contribution"])
            details.update(
                terms=matches[:8],
                omitted=max(0, len(matches) - 8),
                omitted_contribution=sum((row["contribution"] for row in matches[8:]), 0.0),
                exact=exact,
                multiplier=multiplier,
                kinds=sorted({kind for match in matches for kind in match["fields"]}),
            )
        return score


def _expand(chunks: list[dict], scores: list[float], edges: list[dict]) -> dict:
    """Record the winning one-hop edge for the best span in each boosted file."""
    best: dict[str, int] = {}
    for i, chunk in enumerate(chunks):
        path = chunk["path"]
        if path not in best or scores[i] > scores[best[path]]:
            best[path] = i
    roots = sorted(best, key=lambda p: -scores[best[p]])[:3]
    cutoff = scores[best[roots[0]]] * 0.35
    roots = {p: scores[best[p]] for p in roots if scores[best[p]] >= cutoff}
    boost: dict[int, tuple[float, str, str]] = {}
    for edge in edges:
        a, b = edge["source"], edge["target"]
        for origin, target, direction in ((a, b, "imports"), (b, a, "imported_by")):
            if origin in roots and target in best and target not in roots:
                weight = 0.36 if "test" in target.casefold() else 0.22
                bonus = roots[origin] * weight
                idx = best[target]
                if idx not in boost or bonus > boost[idx][0]:
                    boost[idx] = bonus, origin, direction
    for idx, (bonus, _, _) in boost.items():
        scores[idx] += bonus
    return boost


def _rank(files, index, query, limit, mode, explain, *, pins=(), rules=None):
    if mode not in ("full", "lexical", "body", "identifier"):
        raise ValueError("unknown ranking mode")
    query = query.strip()[:1500]
    chunks = index["chunks"]
    results = []
    response = dict(mode=mode, candidates=len(chunks), matched=0, terms=[], results=results)
    if not query or not chunks or limit < 1:
        return response
    scorer = _Scorer(chunks, query, mode == "body")
    if explain:
        response["terms"] = list(scorer.terms)
    scores = [scorer.direct(i, chunk) for i, chunk in enumerate(chunks)]
    matched = max(scores) > 0
    boosts = (
        _expand(chunks, scores, index["edges"])
        if matched and mode in ("full", "identifier")
        else {}
    )
    matches = {}
    if mode == "identifier":
        from .identifier import RULES, align

        # A heuristic suggestion must not propagate along unrelated graph edges.
        matches = align(chunks, query, rules=RULES if rules is None else rules)
        for i, evidence in matches.items():
            scores[i] += evidence["contribution"]
    if not (matched or matches or pins):
        return response
    order = sorted((i for i, s in enumerate(scores) if s > 0), key=lambda i: -scores[i])
    response["matched"] = len(order)
    raw = {i: pos for pos, i in enumerate(order, 1)} if explain else {}
    # First show the strongest match per file, then additional matching spans.
    primary: list[int] = []
    rest: list[int] = []
    seen: set[str] = set()
    for i in order:
        path = chunks[i]["path"]
        (rest if path in seen else primary).append(i)
        seen.add(path)
    picks = primary[:4] + sorted(primary[4:] + rest, key=lambda i: (-scores[i], i))
    if pins:
        # Reserve one true citation per author selection, even beyond the ranked cut.
        # Stable ties and no-match files use the first non-blank span in source order.
        reserved = [
            max(
                (i for i, chunk in enumerate(chunks) if chunk["path"] == path),
                key=scores.__getitem__,
            )
            for path in pins
        ]
        picks = reserved + [i for i in picks if i not in reserved]
    sources: dict[str, list[str]] = {}
    for i in picks[: min(limit, 20)]:
        chunk = chunks[i]
        path = chunk["path"]
        if path not in sources:
            sources[path] = files[path].splitlines()
        start, end = chunk["start"], chunk["end"]
        hit = dict(
            path=path,
            start=start,
            end=end,
            symbol=chunk["symbol"],
            snippet="\n".join(sources[path][start - 1 : end]),
        )
        if explain:
            if mode == "identifier":
                hit["alignment"] = matches.get(i)
                hit["identifier"] = matches[i]["contribution"] if i in matches else 0.0
            direct = scorer.direct(i, chunk, hit)
            bonus, origin, direction = boosts.get(i, (0.0, None, None))
            hit.update(
                rank=len(results) + 1,
                raw_rank=raw[i],
                score=scores[i],
                direct=direct,
                graph=bonus,
                via=dict(path=origin, direction=direction) if origin else None,
            )
        results.append(hit)
    return response


def search(files: dict[str, str], index: dict, query: str, limit: int = 8) -> list[dict]:
    """Exact, one-based citations. No score metadata enters model input or task receipts."""
    return _rank(files, index, query, limit, "full", False)["results"]


def pinned_evidence(files: dict[str, str], index: dict, query: str, pins: list[str]) -> list[dict]:
    """Context-only reservation. Normal search and retrieval diagnostics never use pins."""
    available = {chunk["path"] for chunk in index["chunks"]}
    if not set(pins) <= available:
        raise ValueError("固定文件没有可引用的内容，请取消对空白文件的固定。")
    return _rank(files, index, query, 8, "full", False, pins=pins)["results"]


def diagnose(
    files: dict[str, str], index: dict, query: str, mode: str = "full", limit: int = 20
) -> dict:
    """Read-only retrieval trace for experiments and UI; never calls a model."""
    return _rank(files, index, query, limit, mode, True)
