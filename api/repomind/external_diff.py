"""Import existing-file patches into RepoMind's canonical in-memory format."""

from __future__ import annotations

import hashlib
import re
from collections import deque
from dataclasses import dataclass

from . import indexer, materialize, sandbox

# Tighten raw metadata limits separately from the canonical output limit:
# git --unified=0 may transmit thousands of labels in a tiny affected file.
MAX_HUNKS = 1024
MAX_SECTION_BYTES = 2048


@dataclass(frozen=True, slots=True)
class Normalized:
    patch: str
    updated: dict[str, str]
    paths: list[str]


def _input(raw: str) -> str:
    if (
        not isinstance(raw, str)
        or len(raw) > sandbox.MAX_PATCH_BYTES
        or sandbox._length(raw) > sandbox.MAX_PATCH_BYTES
    ):
        raise ValueError("请输入不超过 64 KiB 的 UTF-8 补丁")
    # A uniform CRLF transport represents an LF patch; arbitrary per-line
    # conversion could silently remove source characters in a mixed diff.
    if "\r" in raw:
        if raw.count("\r\n") != raw.count("\n"):
            raise ValueError("补丁不支持混合换行，请导出 LF 文本")
        raw = raw.replace("\r\n", "\n")
    if not raw.endswith("\n") or sandbox._FORBIDDEN.search(raw):
        raise ValueError("补丁需以换行结束，且不含控制字符")
    return raw


def _headers(raw: str) -> str:
    """Accept Git section labels only on syntactically complete hunk headers."""
    rows = raw[:-1].split("\n")
    hunk_count = 0
    for i, row in enumerate(rows):
        if row.startswith("@@"):
            header = sandbox._HUNK.match(row)
            if not header or (header.end() != len(row) and row[header.end()] != " "):
                raise ValueError("区块标题或函数名分隔符无效")
            hunk_count += 1
            if hunk_count > MAX_HUNKS:
                raise ValueError("区块数量超过 1024，请拆分补丁")
            section = row[header.end() :]
            if sandbox._length(section) > MAX_SECTION_BYTES or indexer.is_sensitive(section):
                raise ValueError("区块标题超过 2 KiB 或疑似含凭据")
            rows[i] = header[0]
    return "\n".join(rows) + "\n"


_INDEX = re.compile(r"index ([0-9a-f]{4,64})\.\.([0-9a-f]{4,64})(?: 100(?:644|755))?")


def _quoted_headers(header: str, patch: str) -> tuple[str, str]:
    """Decode only Git's octal-escaped, non-ASCII UTF-8; never C controls."""
    old, _, rest = patch.partition("\n")
    new, _, body = rest.partition("\n")
    token = old.removeprefix('--- "a/').removesuffix("\t").removesuffix('"')
    if (
        not token.isascii()
        or not 1 <= len(token) <= 16 * indexer.MAX_PATH
        or "\\" not in token
        or not re.fullmatch(r'(?:[^"\\]|\\[23][0-7][0-7])+', token)
    ):
        raise ValueError("文件名不是 Git 的 UTF-8 八进制形式")
    try:
        name = re.sub(
            rb"\\([23][0-7][0-7])", lambda m: bytes([int(m[1], 8)]), token.encode()
        ).decode()
    except UnicodeDecodeError:
        raise ValueError("Git 文件名不是有效的 UTF-8") from None
    suffix = sandbox._header_path(f'{token}"')
    if (
        old != '--- "a/' + suffix
        or new != '+++ "b/' + suffix
        or header != f'diff --git "a/{token}" "b/{token}"'
        or not indexer.is_safe_path(name)
    ):
        raise ValueError("Git 转义路径不安全或与文件头不一致")
    path = sandbox._header_path(name)
    return f"diff --git a/{name} b/{name}", f"--- a/{path}\n+++ b/{path}\n{body}"


def _prefix_headers(header: str, patch: str) -> tuple[str, str]:
    """Recognize --no-prefix by three exact matching headers; never guess strip depth."""
    old, _, rest = patch.partition("\n")
    new, _, body = rest.partition("\n")
    if not old.startswith("--- ") or new != "+++ " + old[4:]:
        return header, patch
    name = old[4:].removesuffix("\t")
    if header != f"diff --git {name} {name}":
        raise ValueError("无前缀补丁的文件名不一致")
    if name.startswith('"'):
        left, right = '"a/' + name[1:], '"b/' + name[1:]
    else:
        left, right = f"a/{name}", f"b/{name}"
    tab = "\t" if old.endswith("\t") else ""
    return f"diff --git {left} {right}", f"--- {left}{tab}\n+++ {right}{tab}\n{body}"


def _git_file(raw: str) -> tuple[str, dict[str, tuple[str, str]]]:
    header, _, patch = raw.partition("\n")
    index = None
    if patch.startswith("index "):
        line, _, patch = patch.partition("\n")
        index = _INDEX.fullmatch(line)
        if index is None:
            raise ValueError("Git 索引格式或文件模式不受支持")
    header, patch = _prefix_headers(header, patch)
    if header.startswith('diff --git "'):
        header, patch = _quoted_headers(header, patch)
    names = sandbox.changed_paths(patch)
    if len(names) != 1 or header != f"diff --git a/{names[0]} b/{names[0]}":
        raise ValueError("Git 补丁路径与文件头不一致")
    return patch, {names[0]: (index[1], index[2])} if index else {}


def _git_files(raw: str) -> tuple[str, dict[str, tuple[str, str]]]:
    # Only an unprefixed marker can introduce a new file; the same text
    # inside a hunk must start with " ", "-" or "+".
    sections = re.split(r"(?m)(?=^diff --git )", raw)[1:]
    if len(sections) > sandbox.MAX_CHANGED:
        raise ValueError("Git 补丁一次最多修改 4 个文件")
    patches = []
    indexes = {}
    for section in sections:
        patch, blobs = _git_file(section)
        patches.append(patch)
        indexes.update(blobs)
    # The combined patch still undergoes the canonical duplicate/path limit check.
    return "".join(patches), indexes


def _blob(algorithm: str, text: str) -> str:
    # Object identity only, not proof of origin or integrity of a remote repository.
    data = text.encode()
    return hashlib.new(
        algorithm, f"blob {len(data)}\0".encode() + data, usedforsecurity=False
    ).hexdigest()


def _check_index(before: str, after: str, index: tuple[str, str]) -> None:
    for algorithm in ("sha1", "sha256"):
        if _blob(algorithm, before).startswith(index[0]) and _blob(algorithm, after).startswith(
            index[1]
        ):
            return
    raise ValueError("Git 索引与快照或变更后的文件不一致，请核对基线和换行")


def normalize(files: dict[str, str], raw: str) -> Normalized:
    """Validate against one immutable snapshot. Never write files or invoke Git."""
    patch = _headers(_input(raw))
    indexes = {}
    if patch.startswith("diff --git "):
        patch, indexes = _git_files(patch)
    paths = sandbox.changed_paths(patch)
    touched = set(paths)
    materialize._check_snapshot(files, touched)
    if not touched.issubset(files):
        raise ValueError("补丁包含快照之外的文件")
    rows = deque(patch[:-1].split("\n"))
    updated = dict(files)
    for path in paths:
        rows.popleft()  # checked old path
        rows.popleft()  # checked new path
        updated[path] = materialize._apply_file(files[path], rows)
        if path in indexes:
            _check_index(files[path], updated[path], indexes[path])
    if rows:
        raise ValueError("补丁末尾存在未处理的内容")
    materialize._check_snapshot(updated, touched)
    changed, canonical = sandbox._patch(files, updated)
    if set(changed) != touched:
        raise ValueError("补丁中含未实际修改的文件")
    return Normalized(patch=canonical, updated=updated, paths=changed)
