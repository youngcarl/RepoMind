"""Bounded in-memory reader for the ZIP32 subset used by RepoMind handoffs.

Only metadata is parsed before all size budgets and member names have been checked.
Do not use ZipExtFile's declared-size truncation as proof of a complete DEFLATE stream.
"""

from __future__ import annotations

import stat
import struct
import unicodedata
import zlib
from dataclasses import dataclass
from zipfile import ZIP_DEFLATED, ZIP_STORED

from . import indexer

MAX_ARCHIVE_BYTES = 8 * 1024 * 1024
_LIMITS = {
    "change.patch": 64 * 1024,
    "verification.json": 8 * 1024 * 1024,
    "PR.md": 512 * 1024,
    "README.txt": 8 * 1024,
}
_ERROR = "交付包格式无效、数据已损坏或超出离线复核限制。"
_END = struct.Struct("<4s4H2IH")
_CENTRAL = struct.Struct("<4s6H3I5H2I")
_LOCAL = struct.Struct("<4s5H3I2H")
_DESCRIPTOR = struct.Struct("<3I")
_UTF8 = 0x800
_STREAM = 0x08
_MAX_RECORDS = len(_LIMITS) + indexer.MAX_FILES + 1024  # Optional empty directory records.


@dataclass(frozen=True, slots=True)
class _Member:
    name: str
    offset: int
    # version required, flags, method, modification time and date
    metadata: tuple[int, int, int, int, int]
    crc: int
    packed: int
    size: int


def _check(valid: bool) -> None:
    if not valid:
        raise ValueError


def _extras(data: bytes, start: int, end: int) -> None:
    # Allow commonplace NTFS/Unix timestamp and ownership records only. In particular,
    # no second Unicode path, ZIP64 sizes, link target or encryption metadata.
    while start < end:
        tag, length = struct.unpack_from("<HH", data, start)
        _check(tag in (0x000A, 0x5455, 0x7855, 0x7875))
        start += 4 + length
    _check(start == end)


def _namespace(members: list[_Member]) -> None:
    names: set[str] = set()
    parents: set[str] = set()
    spellings: dict[str, str] = {}
    count = total = 0
    for member in members:
        name = member.name
        _check(name not in names)
        names.add(name)
        if name in _LIMITS:
            _check(member.size <= _LIMITS[name])
            continue
        _check(name.startswith("source/"))
        directory = name.endswith("/")
        path = name.removesuffix("/")
        _check(name == "source/" or indexer.is_safe_path(path.removeprefix("source/")))
        if directory:
            _check(member.size == 0)
        else:
            count += 1
            total += member.size
            _check(member.size <= indexer.MAX_FILE_BYTES)
            _check(count <= indexer.MAX_FILES and total <= indexer.MAX_SOURCE_BYTES)

        # The same component must have the same spelling everywhere, including
        # implicit directories. An ordinary file cannot also be a parent.
        while path:
            key = unicodedata.normalize("NFKC", path).casefold()
            _check(spellings.setdefault(key, path) == path)
            path = path.rpartition("/")[0]
            if path:
                parents.add(path)
    _check(count > 0 and _LIMITS.keys() <= names)
    _check(not parents.intersection(names))
    _check(all(name[:-1] in parents for name in names if name.endswith("/")))


def _directory(data: bytes) -> tuple[list[_Member], int]:
    # A single disk, no self-extractor, hidden trailers, or unbounded table allocation.
    pos = data.rfind(b"PK\x05\x06", max(0, len(data) - _END.size - 65535))
    _check(pos >= 0)
    _, disk, start_disk, on_disk, count, length, offset, comment = _END.unpack_from(data, pos)
    _check(disk == start_disk == 0 and on_disk == count)
    _check(len(_LIMITS) < count <= _MAX_RECORDS)
    _check(offset + length == pos and pos + _END.size + comment == len(data))
    cursor = offset
    members = []
    for _ in range(count):
        header = _CENTRAL.unpack_from(data, cursor)
        signature, _, version, flags, method, _, _, crc, packed, size = header[:10]
        n, extra, note, volume, _, attrs, local = header[10:]
        _check(signature == b"PK\x01\x02" and volume == 0 and local < offset)
        _check(10 <= version <= 63 and method in (ZIP_STORED, ZIP_DEFLATED))
        _check(not flags & ~(_UTF8 | _STREAM | (6 if method == ZIP_DEFLATED else 0)))
        _check(method != ZIP_STORED or size == packed)
        cursor += _CENTRAL.size
        end = cursor + n + extra + note
        _check(0 < n <= 4 * (indexer.MAX_PATH + 8) and end <= pos)
        name = data[cursor : cursor + n].decode("utf-8" if flags & _UTF8 else "ascii")
        _extras(data, cursor + n, cursor + n + extra)
        kind = stat.S_IFMT(attrs >> 16)
        _check(kind in (0, stat.S_IFDIR if name.endswith("/") else stat.S_IFREG))
        _check(not attrs & 0x408)  # DOS volume label or Windows reparse point.
        _check(not attrs & 0x10 or name.endswith("/"))
        members.append(_Member(name, local, header[2:7], crc, packed, size))
        cursor = end
    _check(cursor == pos)
    members.sort(key=lambda item: item.offset)
    _check(members[0].offset == 0)
    _namespace(members)
    return members, offset


def _payload(data: bytes, item: _Member, boundary: int) -> memoryview:
    """Require every local record to fill its unique slot exactly, including descriptors."""
    local = _LOCAL.unpack_from(data, item.offset)
    _check(local[0] == b"PK\x03\x04" and local[1:6] == item.metadata)
    n, extra = local[-2:]
    start = item.offset + _LOCAL.size
    body = start + n + extra
    end = body + item.packed
    _check(end <= boundary and data[start : start + n] == item.name.encode("utf-8"))
    _extras(data, start + n, body)
    expected = (item.crc, item.packed, item.size)
    if item.metadata[1] & _STREAM:
        _check(local[6:9] in ((0, 0, 0), expected))
        _check(boundary - end in (12, 16))
        trailer = data[end:boundary]
        if len(trailer) == 16:
            _check(trailer[:4] == b"PK\x07\x08")
        _check(_DESCRIPTOR.unpack(trailer[-12:]) == expected)
    else:
        _check(local[6:9] == expected and end == boundary)
    return memoryview(data)[body:end]


def _decode(item: _Member, compressed: memoryview) -> str:
    if item.metadata[2] == ZIP_STORED:
        raw = compressed.tobytes()
    else:
        decoder = zlib.decompressobj(-zlib.MAX_WBITS)
        raw = decoder.decompress(compressed, item.size + 1)
        _check(decoder.eof and not decoder.unused_data and not decoder.unconsumed_tail)
    _check(len(raw) == item.size and zlib.crc32(raw) == item.crc)
    return raw.decode("utf-8")


def read_archive(data: bytes) -> dict[str, str]:
    """Return files with exact names and strict UTF-8 contents. No filesystem access."""
    try:
        _check(type(data) is bytes and len(data) <= MAX_ARCHIVE_BYTES)
        members, offset = _directory(data)
        result = {}
        for i, item in enumerate(members):
            boundary = members[i + 1].offset if i + 1 < len(members) else offset
            text = _decode(item, _payload(data, item, boundary))
            if not item.name.endswith("/"):
                result[item.name] = text
        return result
    except (ValueError, struct.error, zlib.error):
        pass
    # Do not chain decoding errors containing a member name or bytes from its body.
    raise ValueError(_ERROR)
