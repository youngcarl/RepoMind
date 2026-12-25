"""Small in-memory stand-ins for the pinned manifest; no release artifacts required."""

import hashlib
import json
import stat
import zipfile

import pytest

from scripts import oss50_bundle as bundle


def digest(data):
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def tree(tmp_path, monkeypatch):
    root = tmp_path / "repo"

    def put(name, body):
        path = root / bundle.PREFIX / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)

    rows = []
    put("wheels/group/pkg.whl", b"pkg")
    for index in range(50):
        key = f"pkg__pkg-{index}"
        row = dict.fromkeys(bundle.FIELDS, "abc")
        row.update(id=key, group="group", target="pkg.py", sha256=digest(b"source"))
        result = {"outcomes": {}, "independent": True, "native": 2}
        case = dict(
            row,
            wheels={"pkg.whl": digest(b"pkg")},
            baseline=result,
            reference=result,
            test_files={"test_pkg.py": "assert True"},
            bootstrap="",
        )
        raw = json.dumps(case).encode()
        put(f"cases/{key}/case.json", raw)
        put(f"cases/{key}/base.zip", b"source")
        rows.append(dict(row, verified=True, fixture_sha256=digest(raw)))
    raw = json.dumps(dict(model="gpt-6.2-sol", label="first", cases=rows)).encode()
    put("manifest.json", raw)
    monkeypatch.setattr(bundle, "PIN", digest(raw))
    return root


def test_exact_allowlist_and_no_overwrite(tree, tmp_path):
    base = tree / bundle.PREFIX
    for name in (
        "runs/job/log.json",
        "cases/pkg__pkg-0/control.patch",
        "dataset-index.json",
        "cases/unused/base.zip",
        "wheels/group/notes.txt",
        ".env",
    ):
        path = base / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"excluded")
    dest = tmp_path / "fixtures.zip"
    assert bundle.build(tree, dest) == bundle.verify(dest) == bundle.check_tree(tree) == 102
    with zipfile.ZipFile(dest) as z:
        expected = {bundle.MANIFEST, bundle.PREFIX + "wheels/group/pkg.whl"}
        expected.update(
            bundle.PREFIX + f"cases/pkg__pkg-{i}/{file}"
            for i in range(50)
            for file in ("base.zip", "case.json")
        )
        assert set(z.namelist()) == expected
    with pytest.raises(FileExistsError):
        bundle.build(tree, dest)
    again = tmp_path / "again.zip"
    bundle.build(tree, again)
    assert again.read_bytes() == dest.read_bytes()


@pytest.mark.parametrize(
    "file",
    [
        "manifest.json",
        "cases/pkg__pkg-1/case.json",
        "cases/pkg__pkg-49/base.zip",
        "wheels/group/pkg.whl",
    ],
)
def test_bad_input_does_not_publish(tree, tmp_path, file):
    (tree / bundle.PREFIX / file).write_bytes(b"tampered")
    with pytest.raises(ValueError, match="digest mismatch"):
        bundle.build(tree, tmp_path / "fixture.zip")
    assert list(tmp_path.iterdir()) == [tree]


@pytest.mark.parametrize(
    "extra",
    [
        "../outside",
        ".local/oss50/../../escape",
        r".local/oss50/a\b",
        ".local/oss50/COM1.whl",
        ".local/oss50/runs/log.json",
        ".local/oss50/MANIFEST.JSON",
    ],
)
def test_invalid_or_extra_archive_member(tree, tmp_path, extra):
    target = tmp_path / "fixtures.zip"
    bundle.build(tree, target)
    with zipfile.ZipFile(target, "a") as z:
        info = zipfile.ZipInfo(extra)
        info.external_attr = (stat.S_IFREG | 0o644) << 16
        z.writestr(info, b"extra")
    with pytest.raises(ValueError):
        bundle.verify(target)


def test_recomputed_crc_cannot_hide_changed_bytes(tree, tmp_path):
    original = tmp_path / "original.zip"
    changed = tmp_path / "changed.zip"
    bundle.build(tree, original)
    with zipfile.ZipFile(original) as z, zipfile.ZipFile(changed, "w") as out:
        for member in z.infolist():
            out.writestr(member, b"changed" if member.filename.endswith(".whl") else z.read(member))
    with pytest.raises(ValueError, match="digest mismatch"):
        bundle.verify(changed)


def test_extra_wheel_not_bundled_but_rejected_in_checkout(tree, tmp_path):
    (tree / bundle.PREFIX / "wheels/group/extra.whl").write_bytes(b"extra")
    assert bundle.build(tree, tmp_path / "fixtures.zip") == 102
    with pytest.raises(ValueError, match="extra wheel"):
        bundle.check_tree(tree)
