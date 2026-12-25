"""Strict, in-memory application of RepoMind's canonical existing-file patches."""

from __future__ import annotations

from collections import deque
from pathlib import PurePosixPath

from . import indexer, sandbox


def _check_snapshot(files: dict[str, str], changed: set[str]) -> None:
    """Reject instead of skipping or normalizing entries, unlike ZIP ingestion."""
    if not isinstance(files, dict) or not 0 < len(files) <= indexer.MAX_FILES:
        raise ValueError("仓库快照为空或文件数超限")
    seen = set()
    total_bytes = total_lines = 0
    for path, text in files.items():
        if (
            not isinstance(path, str)
            or len(path) > indexer.MAX_PATH
            or not indexer.is_safe_path(path)
            or PurePosixPath(path).suffix.lower() not in indexer._LANGUAGES
            or path.casefold() in seen
        ):
            raise ValueError("快照文件名不安全、类型不受支持或路径冲突")
        seen.add(path.casefold())
        if not isinstance(text, str) or len(text) > indexer.MAX_FILE_BYTES:
            raise ValueError("快照文件类型无效或大小超限")
        size = sandbox._length(text)
        count = text.count("\n") + int(bool(text) and not text.endswith("\n"))
        total_bytes += size
        total_lines += count
        if (
            size > indexer.MAX_FILE_BYTES
            or (path in changed and count > sandbox.MAX_FILE_LINES)
            or total_bytes > indexer.MAX_SOURCE_BYTES
            or total_lines > indexer._MAX_LINES
            or any(len(line) > indexer._MAX_LINE for line in text.split("\n"))
        ):
            raise ValueError("快照内容超过行长、行数或字节限制")
        if sandbox._FORBIDDEN.search(text) or indexer.is_sensitive(text):
            raise ValueError("快照含控制字符、非规范换行或疑似敏感数据")
    for path in seen:
        if any(str(parent) in seen for parent in PurePosixPath(path).parents):
            raise ValueError("快照存在文件与目录路径冲突")
    if not any(text.strip() for text in files.values()):
        raise ValueError("快照必须包含非空白内容")


def _apply_file(text: str, rows: deque[str]) -> str:
    original = sandbox._lines(text)
    updated: list[str] = []
    cursor = 0
    while rows and rows[0].startswith("@@"):
        header = sandbox._HUNK.fullmatch(rows.popleft())
        if not header:
            raise ValueError("无效补丁区块")
        old, removed = sandbox._hunk_range(header[1], header[2])
        new, added = sandbox._hunk_range(header[3], header[4])
        old_end, new_end = old + removed, new + added
        if old < cursor or old_end > len(original):
            raise ValueError("补丁区块重叠或超出基线范围")
        updated.extend(original[cursor:old])
        cursor = old
        if len(updated) != new:
            raise ValueError("补丁的目标行号与已有内容不一致")

        # Header-like text inside a hunk is just content until both counts run out.
        while cursor < old_end or len(updated) < new_end:
            row = rows.popleft()
            prefix, body = row[0], row[1:]
            if rows and rows[0] == sandbox._NO_LF:
                rows.popleft()
            else:
                body += "\n"
            if prefix != "+":
                if cursor >= old_end or body != original[cursor]:
                    raise ValueError("补丁上下文、删除行或换行与指定基线位置不一致")
                cursor += 1
            if prefix != "-":
                if len(updated) >= new_end:
                    raise ValueError("补丁目标区块行数不符")
                updated.append(body)
    updated.extend(original[cursor:])
    if any(not line.endswith("\n") for line in updated[:-1]):
        raise ValueError("文件末尾标记之后仍有内容")
    return "".join(updated)


def apply_patch(files: dict[str, str], patch: str) -> dict[str, str]:
    """Return an independent snapshot or raise ValueError. No fuzzy matching or execution.

    changed_paths validates all framing/counts before the application pass. The final
    re-emission additionally rejects alternate ordering or noncanonical hunk layouts.
    Syntax and behavioral approval are separate from this text-only operation.
    """
    paths = sandbox.changed_paths(patch)
    touched = set(paths)
    _check_snapshot(files, touched)
    if not touched.issubset(files):
        raise ValueError("补丁包含基线之外的文件")
    updated = dict(files)
    rows = deque(patch[:-1].split("\n"))
    for path in paths:
        rows.popleft()  # validated --- a/ header
        rows.popleft()  # validated +++ b/ header
        updated[path] = _apply_file(files[path], rows)
    if rows:
        raise ValueError("补丁含未解析内容")
    _check_snapshot(updated, touched)
    if sandbox._patch(files, updated)[1] != patch:
        raise ValueError("补丁与基线重新生成的规范差异不一致")
    return updated
