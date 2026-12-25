"""Build and check the pinned v1.1.56 Sol50 inputs without importing project code.

From the RepoMind root (Python 3.12, no packages or network needed):
    python -I -S scripts/oss50_bundle.py build
    python -I -S scripts/oss50_bundle.py verify path/to/fixtures.zip
    python -I -S scripts/oss50_bundle.py check-tree path/to/fresh-repo

Verify the archive BEFORE manually unpacking it into a fresh checkout with
no .local/oss50 directory. Preserve the .local/oss50/ prefix, then check-tree.
This tool never extracts or executes archives. The bundle supplies test inputs,
not model responses, a container image, or an offline inference service.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "release" / "RepoMind-v1.1.56-Sol50-Fixtures.zip"
PREFIX = ".local/oss50/"
MANIFEST = PREFIX + "manifest.json"
PIN = "36ea0b97b325a895f71a7c1186e2086f147a11b9679760dabc9fea1ffb3d83ee"
FIELDS = set(
    "id project revision issue question target sha256 fail keep group control_sha test_patch_sha".split()
)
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


def tree_reader(root):
    def read(name):
        safe_path(name)
        path = root
        for part in name.split("/"):
            path = path / part
            require(not path.is_symlink() and not path.is_junction(), "linked fixture")
        require(path.is_file() and path.stat().st_size <= MAX_ENTRY, "invalid file: " + name)
        return path.read_bytes()

    return read


def checked(read, name, digest):
    body = read(name)
    require(hashlib.sha256(body).hexdigest() == digest, "digest mismatch: " + name)
    return body


def entries(read):
    """The frozen manifest authenticates case bytes, which in turn pin wheel hashes."""
    raw = checked(read, MANIFEST, PIN)
    manifest = json.loads(raw)
    rows = manifest["cases"]
    require(
        set(manifest) == {"model", "label", "cases"}
        and manifest["model"] == "gpt-6.2-sol"
        and manifest["label"] == "first"
        and len(rows) == len({c["id"].casefold() for c in rows}) == 50,
        "wrong trial",
    )
    yield MANIFEST, raw
    groups = {}
    for row in rows:
        require(set(row) == FIELDS | {"verified", "fixture_sha256"}, "unexpected manifest field")
        folder = PREFIX + "cases/" + component(row["id"]) + "/"
        name = folder + "case.json"
        raw = checked(read, name, row["fixture_sha256"])
        c = json.loads(raw)
        require(
            set(c) == FIELDS | {"bootstrap", "test_files", "wheels", "baseline", "reference"}
            and all(c[k] == row[k] for k in FIELDS)
            and c["target"] not in c["test_files"]
            and all(
                set(c[k]) == {"outcomes", "native", "independent"}
                for k in ("baseline", "reference")
            ),
            "unexpected fixture content",
        )
        group = component(c["group"])
        require(
            c["wheels"] and groups.setdefault(group, c["wheels"]) == c["wheels"], "wheel conflict"
        )
        yield name, raw
        name = folder + "base.zip"
        yield name, checked(read, name, row["sha256"])

    for group, wheels in sorted(groups.items()):
        for filename, digest in sorted(wheels.items()):
            require(filename.endswith(".whl"), "not a wheel")
            name = PREFIX + "wheels/" + group + "/" + component(filename)
            yield name, checked(read, name, digest)


def check_tree(root):
    names = {name for name, _ in entries(tree_reader(root))}
    # The runner loads every wheel in the group, so extras break reproducibility.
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
                and info.file_size <= MAX_ENTRY
                and info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED),
                "invalid archive member",
            )
            seen.add(info.filename.casefold())
        # ZipFile.read checks CRC; entries also checks the pinned SHA-256 of every member.
        required = {name for name, _ in entries(archive.read)}
        require(required == set(archive.namelist()), "unexpected archive member")
        return len(required)


def build(root, output):
    """Validate the staged archive, then publish atomically without replacing any file."""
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
    except (ValueError, OSError, KeyError, zipfile.BadZipFile) as exc:
        parser.error(str(exc))
    print(f"{args.action}: verified {count} files, 50 cases: {path}")


if __name__ == "__main__":
    main()
