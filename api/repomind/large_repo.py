"""First-stage lexical routing over a pinned Python source archive, not an upload limit override."""

from __future__ import annotations

import io
import keyword
import math
import re
import stat
import tokenize
import zipfile
from collections import Counter
from pathlib import PurePosixPath

from . import indexer

WORD = re.compile(r"[a-zA-Z_][a-zA-Z_0-9]{2,}")
STOP = set(
    "and for the from this that are when with without should but not both using return into instead only keep value values make have while all preserve".split()
)


def mask_comments(text):
    """Never weaken the normal upload filter. Mask standalone comment lines only."""
    if not indexer.is_sensitive(text):
        return text
    lines = text.split("\n")
    try:
        for token in tokenize.generate_tokens(io.StringIO(text).readline):
            lineno, col = token.start
            if (
                token.type == tokenize.COMMENT
                and indexer.is_sensitive(token.string)
                and not lines[lineno - 1][:col].strip()
            ):
                lines[lineno - 1] = lines[lineno - 1][:col] + f"# [withheld comment L{lineno}]"
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return None
    clean = "\n".join(lines)
    if indexer.is_sensitive(clean):
        return None
    return clean


def select(archive, question, *, limit=28, budget=560_000, router=None):
    """Read, never extract. A second pass applies the normal upload and secret filters."""
    if not 1 <= limit <= indexer.MAX_FILES or not 1 <= budget <= indexer.MAX_SOURCE_BYTES:
        raise ValueError("invalid selection bounds")
    terms = set(WORD.findall(question.lower())) - STOP
    # A single symbol may also be a stopword in a prose query (e.g. value).
    symbol = question.strip()
    if not terms and symbol.isidentifier() and symbol.isascii() and not keyword.iskeyword(symbol):
        terms = {symbol.lower()}
    if not terms:
        raise ValueError("no lexical terms")
    word = WORD if len(symbol) >= 3 else re.compile(r"[a-zA-Z_][a-zA-Z_0-9]*")
    rows, df, paths = [], Counter(), set()
    symbols = {}
    sanitized = {}
    with zipfile.ZipFile(archive) as z:
        entries = z.infolist()
        if len(entries) > 50000 or sum(f.file_size for f in entries) > 384 * 1024**2:
            raise ValueError("checkout too large")
        roots = {f.filename.partition("/")[0] for f in entries}
        if len(roots) != 1:
            raise ValueError("expected a single checkout root")
        source_count = 0
        for info in entries:
            path = info.filename.partition("/")[2]
            if not path.endswith(".py") or info.is_dir():
                continue
            source_count += 1
            if (
                not indexer.is_safe_path(path)
                or info.flag_bits & 1
                or stat.S_IFMT(info.external_attr >> 16) not in (0, stat.S_IFREG)
                or not 0 < info.file_size <= indexer.MAX_FILE_BYTES
            ):
                continue
            if path.casefold() in paths:
                raise ValueError("ambiguous source path")
            paths.add(path.casefold())
            try:
                text = z.read(info).decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
            except UnicodeDecodeError:
                continue
            clean = mask_comments(text)
            if clean is None:
                continue
            if clean != text:
                sanitized[path] = clean.encode()
            lower = clean.lower()
            freq = Counter(t for t in word.findall(lower) if t in terms)
            stems = set(word.findall(str(PurePosixPath(path).with_suffix("")).lower())) & terms
            if router is not None:
                if re.search(
                    r"(^|/)(?:tests?|testing|docs?|examples?|benchmarks?|vendor|_vendor|packages|scripts)/|(?:^|/)(?:test_|conftest\.|setup\.)",
                    path,
                ):
                    continue
                symbols[path] = re.findall(r"(?m)^\s*(?:async +def|def|class)\s+(\w+)", clean)
            if not (freq or stems) and router is None:
                continue
            if (
                len(text.splitlines()) > 8000
                or any(len(s) > 2048 for s in text.split("\n"))
                or indexer.has_unsafe_controls(text)
            ):
                continue
            defs = set(re.findall(r"(?m)^\s*(?:async +def|def|class)\s+(\w+)", lower)) & terms
            df.update(freq.keys() | stems)
            rows.append((path, info, freq, stems, defs))

        def rank(row):
            path, info, freq, stems, defs = row
            score = sum(
                math.log1p((1 + len(rows)) / (1 + df[k]))
                * (math.log1p(min(20, freq[k])) + 4 * (k in stems) + 6 * (k in defs))
                for k in freq.keys() | stems
            )
            return (-score, path)

        ranked = sorted(rows, key=rank)
        if router is not None:
            # Only path names and sanitized declarations enter the locator.
            choices = router(question, {row[0]: symbols[row[0]] for row in ranked})
            if not choices or len(choices) > 6 or not set(choices).issubset(symbols):
                raise ValueError("untrusted route")
            ranked.sort(
                key=lambda row: choices.index(row[0]) if row[0] in choices else len(choices)
            )
        raw = io.BytesIO()
        used = n = 0
        with zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED) as out:
            for path, info, *_ in ranked:
                if used + info.file_size > budget:
                    continue
                out.writestr("checkout/" + path, sanitized.get(path) or z.read(info))
                used += info.file_size
                n += 1
                if n == limit:
                    break
        blob = raw.getvalue()
    files = indexer.ingest(blob)
    return (
        blob,
        files,
        dict(
            entries=len(entries),
            python_files=source_count,
            matched=len(rows),
            selected=len(files),
            masked_files=sorted(set(files) & sanitized.keys()),
            bytes=used,
        ),
    )
