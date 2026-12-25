"""Build or verify a pinned v1.1.58 Sol100 input bundle. Python 3.12, stdlib only.

    python -I -S scripts/oss100_bundle.py build
    python -I -S scripts/oss100_bundle.py verify path/to/fixtures.zip
    python -I -S scripts/oss100_bundle.py check-tree path/to/fresh-repo

Verify before unpacking into a fresh checkout with no .local/oss100 directory.
Keep the .local/oss100/ prefix and run check-tree afterwards. Nothing here
extracts or executes the fixtures. No model output, logs or dataset indices
are included.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import stat
import tempfile
import zipfile
from email.parser import BytesHeaderParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "release" / "RepoMind-v1.1.58-Sol100-Fixtures.zip"
PREFIX = ".local/oss100/"
MANIFEST = PREFIX + "manifest.json"
PIN = "fa51e8eca30105c27bfff1adc715b5fec1aebab15dee03c1583dad64007be8b5"
FIELDS = set(
    "id project revision issue question target sha256 fail keep group control_sha test_patch_sha".split()
)
MAX_BASE = 96 * 1024**2
MAX_ENTRY = 16 * 1024**2
MAX_FILES = 512


def require(ok, message):
    if not ok:
        raise ValueError(message)


def component(name):
    require(
        isinstance(name, str)
        and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.+-]{0,199}", name)
        and not name.endswith(".")
        and not re.fullmatch(r"CON|PRN|AUX|NUL|(?:COM|LPT)[0-9]", name.split(".")[0], re.I),
        "unsafe path",
    )
    return name


def safe_path(name):
    require(name.startswith(PREFIX), "unsafe prefix")
    for part in name[len(PREFIX) :].split("/"):
        component(part)


def valid_size(name, size):
    if name.startswith(PREFIX + "cases/") and name.endswith("/base.zip"):
        return 0 < size < MAX_BASE
    return 0 < size <= MAX_ENTRY


def tree_reader(root):
    def read(name):
        safe_path(name)
        path = root
        for part in name.split("/"):
            path = path / part
            require(not path.is_symlink() and not path.is_junction(), "linked fixture")
        require(path.is_file() and valid_size(name, path.stat().st_size), "invalid file: " + name)
        return path.read_bytes()

    return read


def checked(read, name, digest):
    body = read(name)
    require(hashlib.sha256(body).hexdigest() == digest, "digest mismatch: " + name)
    return body


def pure_wheel(filename, body):
    """Check the distribution's own WHEEL, not vendored metadata deeper in its tree."""
    require(filename.endswith("-none-any.whl"), "not a pure wheel")
    with zipfile.ZipFile(io.BytesIO(body)) as wheel:
        metadata = [
            info
            for info in wheel.infolist()
            if info.filename.count("/") == 1 and info.filename.endswith(".dist-info/WHEEL")
        ]
        require(
            len(metadata) == 1 and 0 < metadata[0].file_size <= 65536,
            "invalid wheel metadata",
        )
        headers = BytesHeaderParser().parsebytes(wheel.read(metadata[0]))
    tags = headers.get_all("Tag", [])
    require(
        headers.get("Root-Is-Purelib", "").lower() == "true"
        and tags
        and all(tag.endswith("-none-any") for tag in tags),
        "not a pure wheel",
    )


def entries(read):
    """Follow hashes from the frozen manifest, never enumerate input directories."""
    raw = checked(read, MANIFEST, PIN)
    manifest = json.loads(raw)
    rows = manifest["cases"]
    require(
        set(manifest) == {"model", "label", "cases"}
        and manifest["model"] == "gpt-6.2-sol"
        and manifest["label"] == "first"
        and isinstance(rows, list)
        and len(rows) == len({component(c["id"]).casefold() for c in rows}) == 100,
        "wrong trial",
    )
    yield MANIFEST, raw
    groups = {}
    for row in rows:
        require(
            set(row) == FIELDS | {"verified", "fixture_sha256"} and type(row["verified"]) is bool,
            "unexpected manifest field",
        )
        folder = PREFIX + "cases/" + row["id"] + "/"
        name = folder + "case.json"
        raw = checked(read, name, row["fixture_sha256"])
        case = json.loads(raw)
        require(
            set(case) == FIELDS | {"bootstrap", "test_files", "wheels", "baseline", "reference"}
            and all(case[k] == row[k] for k in FIELDS)
            and case["target"] not in case["test_files"]
            and all(
                set(case[k]) == {"outcomes", "native", "independent"}
                for k in ("baseline", "reference")
            ),
            "unexpected fixture content",
        )
        group = component(case["group"])
        wheels = case["wheels"]
        require(
            isinstance(wheels, dict) and wheels and groups.setdefault(group, wheels) == wheels,
            "wheel conflict",
        )
        yield name, raw
        name = folder + "base.zip"
        yield name, checked(read, name, row["sha256"])

    for group, wheels in sorted(groups.items()):
        for filename, digest in sorted(wheels.items()):
            name = PREFIX + "wheels/" + group + "/" + component(filename)
            body = checked(read, name, digest)
            pure_wheel(filename, body)
            yield name, body


def check_tree(root):
    names = {name for name, _ in entries(tree_reader(root))}
    # The runner loads every wheel in a selected group, including any stale local extras.
    folders = {name.rsplit("/", 1)[0] for name in names if name.endswith(".whl")}
    for folder in folders:
        require(
            all(folder + "/" + p.name in names for p in (root / folder).glob("*.whl")),
            "extra wheel",
        )
    return len(names)


def verify(path):
    with zipfile.ZipFile(path) as archive:
        members = archive.infolist()
        require(len(members) <= MAX_FILES and not archive.comment, "unexpected archive metadata")
        seen = set()
        for info in members:
            safe_path(info.filename)
            require(
                info.filename == info.orig_filename
                and info.filename.casefold() not in seen
                and stat.S_ISREG(info.external_attr >> 16)
                and not info.extra
                and not info.comment
                and not info.flag_bits & 1
                and valid_size(info.filename, info.file_size)
                and info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED),
                "invalid archive member",
            )
            seen.add(info.filename.casefold())
        required = {name for name, _ in entries(archive.read)}
        require(required == set(archive.namelist()), "unexpected archive member")
        return len(required)


def build(root, output):
    """Publish atomically without replacing an existing release."""
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    stage = tempfile.NamedTemporaryFile(dir=output.parent, suffix=".part", delete=False)
    temp = Path(stage.name)
    try:
        with stage, zipfile.ZipFile(stage, "w") as archive:
            for name, body in entries(tree_reader(root)):
                info = zipfile.ZipInfo(name)
                info.create_system = 3
                info.external_attr = (stat.S_IFREG | 0o644) << 16
                if name.endswith(".json"):
                    info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, body)
        count = verify(temp)
        os.link(temp, output)
        return count
    finally:
        temp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("action", choices=("build", "verify", "check-tree"))
    parser.add_argument(
        "path", type=Path, nargs="?", help="archive, or checkout root for check-tree"
    )
    args = parser.parse_args()
    path = args.path or (ROOT if args.action == "check-tree" else OUTPUT)
    try:
        if args.action == "check-tree":
            count = check_tree(path)
        elif args.action == "build":
            count = build(ROOT, path)
        else:
            count = verify(path)
    except (ValueError, OSError, KeyError, TypeError, zipfile.BadZipFile) as exc:
        parser.error(str(exc))
    print(f"{args.action}: verified {count} files, 100 cases: {path}")


if __name__ == "__main__":
    main()
