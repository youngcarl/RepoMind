"""Offline ZIP framing, path identity and actual expansion limits, independent of JSON semantics."""

import io
import stat
import struct
import zipfile
import zlib
from types import SimpleNamespace

import pytest
from repomind import handoff, indexer
from repomind.handoff_archive import MAX_ARCHIVE_BYTES, read_archive
from repomind.sample import SAMPLE_EDITS, SAMPLE_FILES, SAMPLE_PROMPT
from repomind.sandbox import validate_edits
from repomind.snapshots import digest

_ROOT = {
    "README.txt": "first document",
    "PR.md": "提案\n",
    "verification.json": "not JSON: checked separately",
    "change.patch": "not a diff: checked separately",
}
_FILES = {**_ROOT, "source/kit/示例.py": "## 测试\r\n", "source/__init__.py": ""}
_ERROR = "交付包格式无效、数据已损坏或超出离线复核限制。"


class Stream(io.BytesIO):
    def seek(self, *args):
        raise io.UnsupportedOperation("write-only stream")


def archive(files=None, method=zipfile.ZIP_DEFLATED, *, streaming=False):
    buffer = Stream() if streaming else io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=method) as z:
        for name, body in (_FILES if files is None else files).items():
            z.writestr(name, body)
    return buffer.getvalue()


def rejected(blob):
    with pytest.raises(ValueError) as exc:
        read_archive(blob)
    assert str(exc.value) == _ERROR
    assert exc.value.__context__ is None


def test_official_handoff_round_trip_without_extracting_sources():
    _, diff = validate_edits(SAMPLE_FILES, SAMPLE_EDITS)
    repo = SimpleNamespace(
        name="demo",
        revision=digest(SAMPLE_FILES),
        files=SAMPLE_FILES,
        graph=indexer.build_index(SAMPLE_FILES),
    )
    task = SimpleNamespace(
        status="approved",
        review={"decision": "approve", "actor": "Ren", "at": "now", "comment": "ok"},
        id="1" * 32,
        mode="demo",
        model=None,
        checks=[],
        refs=[],
        usage={},
        plan=[],
        requested_by="Dev",
        prompt=SAMPLE_PROMPT,
        diff=diff,
        summary="合成样例",
    )
    decoded = read_archive(handoff.package(task, repo))
    assert decoded["change.patch"] == diff
    assert decoded.keys() == _ROOT.keys() | {"source/" + path for path in SAMPLE_FILES}
    assert all(decoded["source/" + p] == source for p, source in SAMPLE_FILES.items())


@pytest.mark.parametrize("method", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
@pytest.mark.parametrize("streaming", [False, True])
def test_streaming_and_seekable_writers_preserve_exact_utf8(method, streaming):
    files = {"source/": "", "source/kit/": "", **_FILES}
    assert read_archive(archive(files, method, streaming=streaming)) == _FILES


def test_streaming_without_the_optional_final_descriptor_signature():
    data = archive(streaming=True)
    central = data.index(b"PK\x01\x02")
    assert data[central - 16 : central - 12] == b"PK\x07\x08"
    shortened = bytearray(data[: central - 16] + data[central - 12 :])
    # Only the central directory moves, since the omitted signature was the last one.
    struct.pack_into("<I", shortened, shortened.index(b"PK\x05\x06") + 16, central - 4)
    assert read_archive(bytes(shortened)) == _FILES


def test_portable_repack_with_timestamp_and_comment():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.comment = b"review"
        for name, text in reversed(_FILES.items()):
            meta = zipfile.ZipInfo(name)
            meta.extra = struct.pack("<HHBI", 0x5455, 5, 1, 1_700_000_000)
            meta.comment = b"note"
            z.writestr(meta, text)
    assert read_archive(buf.getvalue()) == _FILES


@pytest.mark.parametrize(
    "name",
    [
        "extra",
        "readme.txt",
        "source/../untrusted.py",
        "/source/root.py",
        "source//extra.py",
        "source/kit\\win.py",
        "source/.env",
        "source/private_key.py",
        "source/NUL.txt",
        "source/kit/\u202eevil.py",
        "source/kit/e\u0301.py",
        "source/kit/aux.py",
        "source/Kit/other.py",
        "source/kit/示例.PY",
        "source/ｋit/extra.py",
        "source/kit",
        "source/__init__.py/main.py",
        "source/unused/",
        "source/kit/示例.py/",
    ],
)
def test_path_namespace_and_directory_aliases(name):
    # On Windows ZipInfo canonicalizes backslashes before writing. Exercise the actual
    # nonportable bytes in both headers, rather than the writer's normalized alias.
    ordinary = name.replace("\\", "/")
    data = archive({**_FILES, ordinary: ""})
    rejected(data.replace(ordinary.encode(), name.encode()))


def test_duplicate_members_missing_components_or_directory_with_data():
    for required in _ROOT:
        rejected(archive({name: value for name, value in _FILES.items() if name != required}))
    rejected(archive(_ROOT))
    rejected(archive({**_FILES, "source/kit/": "not empty"}))
    buf = io.BytesIO(archive())
    with zipfile.ZipFile(buf, "a") as z, pytest.warns(UserWarning):
        z.writestr("source/__init__.py", "second")
    rejected(buf.getvalue())


@pytest.mark.parametrize("field", ["PR.md", "source/kit/示例.py"])
def test_invalid_utf8_is_not_replaced_or_echoed(field):
    rejected(archive({**_FILES, field: b"private/path.py:\xff"}))


def test_unsupported_encoding_and_ambiguous_name_metadata():
    data = archive({"source/visible.py": "", **_ROOT})
    for invalid in (b"source/vis\x00ble.py", b"source/vis\xffble.py"):
        rejected(data.replace(b"source/visible.py", invalid))
    for extra in [b"\x01", struct.pack("<HH", 0x5455, 30), struct.pack("<HH", 0x7075, 0)]:
        info = zipfile.ZipInfo("source/stuff.py")
        info.extra = extra
        rejected(archive({**_ROOT, info: ""}))
    for method in (zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA):
        rejected(archive(method=method))


@pytest.mark.parametrize(
    "attrs",
    [
        stat.S_IFLNK << 16,
        stat.S_IFIFO << 16,
        stat.S_IFSOCK << 16,
        stat.S_IFDIR << 16,
        0x10,
        0x400,
        0x08,
    ],
)
def test_special_members_rejected_even_with_regular_names(attrs):
    data = bytearray(archive())
    central = data.index(b"PK\x01\x02")
    struct.pack_into("<I", data, central + 38, attrs)
    rejected(bytes(data))


def test_no_unclaimed_bytes_duplicate_offsets_or_mismatched_records():
    data = archive()
    directory = data.index(b"PK\x01\x02")
    second = data.index(b"PK\x01\x02", directory + 1)
    end = data.index(b"PK\x05\x06")
    for broken in [
        b"",
        b"not a zip",
        data[:-1],
        data[:directory],
        data + b"tail",
        b"prefix" + data,
        data + data,
    ]:
        rejected(broken)
    for offset in (
        0,
        6,
        8,
        14,
        18,
        22,
        26,
        28,
        30,  # Local signature, flags, payload and name.
        directory,
        directory + 8,
        directory + 10,
        directory + 16,
        directory + 20,
        directory + 24,
        directory + 28,
        directory + 34,
        directory + 42,
        directory + 46,
        end + 4,
        end + 6,
        end + 8,
        end + 10,
        end + 12,
        end + 16,
        end + 20,
    ):
        broken = bytearray(data)
        broken[offset] ^= 1
        rejected(bytes(broken))
    overlap = bytearray(data)
    struct.pack_into("<I", overlap, second + 42, 0)
    rejected(bytes(overlap))
    # Valid EOCD and two matching counts must still describe exactly the entire directory.
    undercount = bytearray(data)
    struct.pack_into("<HH", undercount, end + 8, 5, 5)
    rejected(bytes(undercount))


@pytest.mark.parametrize("flag", [1, 0x40, 0x2000])
def test_encryption_rejected_even_when_local_and_central_flags_match(flag):
    data = bytearray(archive())
    for offset in (6, data.index(b"PK\x01\x02") + 8):
        struct.pack_into("<H", data, offset, flag)
    rejected(bytes(data))


def test_bad_data_descriptor_crc_and_deflate_streams_fail_closed():
    streamed = bytearray(archive(streaming=True))
    streamed[streamed.index(b"PK\x07\x08") + 4] ^= 1
    rejected(bytes(streamed))
    stored = bytearray(archive(method=zipfile.ZIP_STORED))
    stored[stored.index(b"first document")] ^= 1
    rejected(bytes(stored))
    broken = bytearray(archive())
    broken[30 + len("README.txt")] = 0x07  # Invalid DEFLATE block.
    rejected(bytes(broken))


def test_packed_payload_cannot_hide_trailing_bytes_after_an_otherwise_valid_stream():
    data = bytearray(archive())
    central = data.index(b"PK\x01\x02")
    body = 30 + len("README.txt")
    payload_size = struct.unpack_from("<I", data, 18)[0]
    prefix = zlib.compress(b"x", wbits=-15)
    assert len(prefix) < payload_size
    data[body : body + len(prefix)] = prefix
    # Header sizes, CRC and output all agree; bytes remain after the DEFLATE end.
    for crc_pos in (14, central + 16):
        struct.pack_into("<I", data, crc_pos, zlib.crc32(b"x"))
        struct.pack_into("<I", data, crc_pos + 8, 1)
    rejected(bytes(data))


def test_decompressed_prefix_with_forged_matching_crc_is_not_the_full_stream():
    data = bytearray(archive({**_FILES, "README.txt": "x" * 50000}))
    central = data.index(b"PK\x01\x02")
    for crc_pos in (14, central + 16):
        struct.pack_into("<I", data, crc_pos, zlib.crc32(b"x"))
        struct.pack_into("<I", data, crc_pos + 8, 1)
    rejected(bytes(data))


@pytest.mark.parametrize(
    ("name", "size"),
    [
        ("PR.md", 512 * 1024),
        ("README.txt", 8 * 1024),
        ("change.patch", 64 * 1024),
        ("verification.json", 8 * 1024 * 1024),
        ("source/limit.py", 128 * 1024),
    ],
)
def test_per_member_byte_budgets_allow_high_ratio_but_not_one_extra_byte(name, size):
    value = "界" * (size // 3) + "x" * (size % 3)
    assert read_archive(archive({**_FILES, name: value}))[name] == value
    rejected(archive({**_FILES, name: value + "x"}))


def test_archive_source_count_and_total_expanded_bytes():
    assert MAX_ARCHIVE_BYTES == 8 * 1024 * 1024
    rejected(b"x" * (MAX_ARCHIVE_BYTES + 1))
    many = {**_ROOT, **{f"source/f{i}.py": "" for i in range(300)}}
    assert read_archive(archive(many)) == many
    rejected(archive({**many, "source/extra.py": ""}))
    full = {**_ROOT, **{f"source/a{i}.py": "0" * (128 * 1024) for i in range(16)}}
    assert read_archive(archive(full)) == full
    rejected(archive({**full, "source/extra.py": "1"}))
