"""Offline Sol100 packaging tests; no downloaded datasets or release builds."""

import hashlib
import io
import json
import stat
import zipfile

import pytest

from scripts import oss100_bundle as bundle

WHEEL = "pkg-1.0-py3-none-any.whl"
WHEEL_PATH = bundle.PREFIX + "wheels/group/" + WHEEL
FIRST = bundle.PREFIX + "cases/pkg__pkg-0/"


def digest(body):
    return hashlib.sha256(body).hexdigest()


def wheel(pure="true", tag="py3-none-any"):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr(
            "pkg-1.0.dist-info/WHEEL",
            f"Wheel-Version: 1.0\nRoot-Is-Purelib: {pure}\nTag: {tag}\n",
        )
    return stream.getvalue()


@pytest.fixture(scope="module")
def source(tmp_path_factory):
    root = tmp_path_factory.mktemp("sol100")
    rows = []
    dependency = wheel()
    files = {WHEEL_PATH: dependency}
    for index in range(100):
        key = f"pkg__pkg-{index}"
        row = dict.fromkeys(bundle.FIELDS, "abc")
        row.update(
            id=key,
            group="group",
            target="pkg.py",
            fail=["test_pkg.py::test_fix"],
            keep=["test_pkg.py::test_keep"],
            sha256=digest(b"source"),
        )
        case = dict(
            row,
            wheels={WHEEL: digest(dependency)},
            test_files={"test_pkg.py": "assert True"},
            bootstrap="",
        )
        for name, outcome in (("baseline", "failed"), ("reference", "passed")):
            outcomes = {row["fail"][0]: outcome, row["keep"][0]: "passed"}
            case[name] = dict(outcomes=outcomes, independent=True, native=2)
        raw = json.dumps(case).encode()
        files[bundle.PREFIX + f"cases/{key}/case.json"] = raw
        files[bundle.PREFIX + f"cases/{key}/base.zip"] = b"source"
        rows.append(dict(row, verified=False, fixture_sha256=digest(raw)))
    files[bundle.MANIFEST] = json.dumps(
        dict(model="gpt-6.2-sol", label="first", cases=rows)
    ).encode()
    for name, body in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    for extra in (
        "runs/log.json",
        "full-index.json",
        "cases/pkg__pkg-0/control.patch",
        "cases/unused/base.zip",
        "wheels/unused/" + WHEEL,
        "wheels/group/notes.txt",
        ".env",
    ):
        path = root / bundle.PREFIX / extra
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"excluded")
    return root, files


@pytest.fixture
def staged(monkeypatch, source):
    root, files = source
    monkeypatch.setattr(bundle, "PIN", digest(files[bundle.MANIFEST]))
    return root, files.copy()


def test_exact_allowlist_reproducible_and_no_clobber(staged, tmp_path):
    root, files = staged
    assert bundle.OUTPUT.name == "RepoMind-v1.1.58-Sol100-Fixtures.zip"
    assert bundle.PREFIX == ".local/oss100/"
    target = tmp_path / "fixtures.zip"
    assert bundle.build(root, target) == bundle.verify(target) == bundle.check_tree(root) == 202
    with zipfile.ZipFile(target) as archive:
        assert {n: archive.read(n) for n in archive.namelist()} == files
    with pytest.raises(FileExistsError):
        bundle.build(root, target)
    second = tmp_path / "second.zip"
    bundle.build(root, second)
    assert second.read_bytes() == target.read_bytes()


@pytest.mark.parametrize(
    "name", [bundle.MANIFEST, FIRST + "case.json", FIRST + "base.zip", WHEEL_PATH]
)
def test_tampered_input_fails_even_with_valid_crc(staged, name):
    _, files = staged
    files[name] = b"tampered"
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for path, body in files.items():
            info = zipfile.ZipInfo(path)
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(info, body)
    with pytest.raises(ValueError, match="digest mismatch"):
        bundle.verify(stream)


def test_wrong_pin_never_publishes(staged, monkeypatch, tmp_path):
    root, _ = staged
    monkeypatch.setattr(bundle, "PIN", "0" * 64)
    with pytest.raises(ValueError, match="digest mismatch"):
        bundle.build(root, tmp_path / "fixtures.zip")
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("mode", ["missing", "duplicate", "retry", "model", "extra", "patch"])
def test_even_a_repinned_unexpected_trial_is_rejected(staged, monkeypatch, mode):
    _, files = staged
    manifest = json.loads(files[bundle.MANIFEST])
    rows = manifest["cases"]
    if mode == "missing":
        rows.pop()
    elif mode == "duplicate":
        rows[-1]["id"] = rows[0]["id"].upper()
    elif mode == "retry":
        manifest["label"] = "retry"
    elif mode == "model":
        manifest["model"] = "other"
    elif mode == "extra":
        manifest["runs"] = []
    else:
        case = json.loads(files[FIRST + "case.json"])
        case["patch"] = "not an input"
        body = json.dumps(case).encode()
        files[FIRST + "case.json"] = body
        rows[0]["fixture_sha256"] = digest(body)
    files[bundle.MANIFEST] = json.dumps(manifest).encode()
    monkeypatch.setattr(bundle, "PIN", digest(files[bundle.MANIFEST]))
    with pytest.raises(ValueError):
        list(bundle.entries(files.__getitem__))


@pytest.mark.parametrize(
    "extra",
    [
        "../outside",
        ".local/oss50/manifest.json",
        ".local/oss100/../../escape",
        r".local/oss100/a\b",
        ".local/oss100/COM1.whl",
        ".local/oss100/runs/log.json",
        ".local/oss100/MANIFEST.JSON",
    ],
)
def test_extra_or_unsafe_archive_member(staged, tmp_path, extra):
    root, _ = staged
    target = tmp_path / "fixtures.zip"
    bundle.build(root, target)
    with zipfile.ZipFile(target, "a") as archive:
        info = zipfile.ZipInfo(extra)
        info.external_attr = (stat.S_IFREG | 0o644) << 16
        archive.writestr(info, b"extra")
    with pytest.raises(ValueError):
        bundle.verify(target)


def test_unpinned_local_wheel_rejected_by_runner_preflight(staged):
    root, _ = staged
    path = root / bundle.PREFIX / "wheels/group/stale.whl"
    path.write_bytes(b"extra")
    try:
        with pytest.raises(ValueError, match="extra wheel"):
            bundle.check_tree(root)
    finally:
        path.unlink()


def test_pure_wheel_requires_matching_tag_and_metadata():
    with pytest.raises(ValueError, match="pure wheel"):
        bundle.pure_wheel("pkg-1.0-cp312-cp312-win_amd64.whl", wheel())
    with pytest.raises(ValueError, match="pure wheel"):
        bundle.pure_wheel(WHEEL, wheel(pure="false"))
    with pytest.raises(ValueError, match="pure wheel"):
        bundle.pure_wheel(WHEEL, wheel(tag="cp312-abi3-manylinux_x86_64"))


def test_source_size_bound_is_exclusive_and_specific():
    limit = 96 * 1024**2
    assert bundle.valid_size(FIRST + "base.zip", limit - 1)
    assert not bundle.valid_size(FIRST + "base.zip", limit)
    assert not bundle.valid_size(FIRST + "case.json", limit - 1)
    assert not bundle.valid_size(WHEEL_PATH, limit - 1)
