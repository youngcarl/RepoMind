"""Offline comparisons of synthetic OSS50 batches, including real handoff verification."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
from repomind.handoff_check import verify

from api.tests.test_handoff_check import modify
from api.tests.test_oss50_report import case, make, write
from scripts import oss50_compare as compare
from scripts import oss50_report as report


def evidence(folder, i):
    return folder / case(i)["id"] / "report.json"


def batches(tmp_path, *, full=False):
    old, retry, new = (tmp_path / k for k in ("old", "retry", "fresh"))
    n = 34 if full else 2
    make(old, delivered=range(1, n + 1))
    make(
        retry,
        numbers=range(n + 1, 51),
        delivered=range(n + 1, 41) if full else (3,),
        retry=True,
        parent=old,
    )
    make(new, delivered=(1, *range(3, n + 2), 41))
    for i in range(1, 51):
        dest = evidence(new, i)
        row = report.read(dest)
        # The PR heading embeds the first eight characters of this fixture's ID.
        row.update(profile="grounded-v2", task=f"abababab{i + 100:024x}")
        if row["ok"]:
            path = dest.parent / "review.zip"
            raw = modify(path.read_bytes(), [(("task_id",), row["task"])], rehash=True)
            row["archive"] = verify(raw)["archive_sha256"]
            path.write_bytes(raw)
        write(dest, row)
    return old, retry, new


def test_isolated_comparison_separates_first_retry_and_unavailable(tmp_path):
    old, retry, new = batches(tmp_path, full=True)
    path = evidence(new, 50)
    item = report.read(path)
    for field in ("task", "baseline", "usage", "stages", "diagnosis"):
        item.pop(field)
    item.update(
        stage="locating",
        failure="ProviderError",
        locator=dict(usage=dict(calls=1, reported_calls=0, input_tokens=0, output_tokens=0)),
    )
    write(path, item)
    out = tmp_path / "out/RepoMind-v1.1.57-Compare"
    args = [
        sys.executable,
        "-I",
        "-S",
        "-B",
        str(Path(compare.__file__).resolve()),
        str(old),
        str(retry),
        str(new),
        "--out",
        str(out),
    ]
    subprocess.run(args, cwd=tmp_path, timeout=40, check=True, capture_output=True)
    encoded = Path(str(out) + ".json").read_bytes()
    html = Path(str(out) + ".html").read_text("utf8")
    data = json.loads(encoded)
    assert data["paired"] == dict(
        planned=50,
        old_delivered=34,
        new_delivered=35,
        delta=1,
        delta_pp=2,
        transitions=dict(gained=2, regressed=1, both_passed=33, both_failed=13, unavailable=1),
    )
    assert data["old_combined"]["cumulative_delivered"] == 40
    assert data["old_retry"]["delivered"] == 6
    assert data["legacy_unresolved"] == dict(
        planned=10, delivered=1, unavailable=1, ids=[case(i)["id"] for i in range(41, 51)]
    )
    assert data["new_first"]["lower_bound"] and data["new_first"]["planned"] == 50
    assert data["old_first"]["total_usage"]["calls"] == 150
    assert data["usage_delta"] == dict(
        calls=-2, reported_calls=-3, input_tokens=-17, output_tokens=-11
    )
    assert sum(p["planned"] for p in data["projects"].values()) == 50
    assert sum(p["transitions"]["gained"] for p in data["projects"].values()) == 2
    rows = data["results"]
    assert len(rows) == 50 and rows[0]["retry"] is None
    assert rows[34]["retry"]["ok"] and rows[34]["transition"] == "gained"
    assert rows[40]["legacy_unresolved"] and rows[40]["transition"] == "gained"
    assert rows[49]["transition"] == "unavailable"
    assert "68% → 70%" in html and "旧版两轮遗留 10 题" in html and "仅为下限" in html
    assert "不是盲测或官方榜单" in html and "复测不回填" in html
    assert html.count("<article ") == 50 and case(1)["issue"] in html
    assert "<script>bad()" not in html and "&lt;script&gt;bad()" in html
    assert b"not_for_export" not in encoded and "not_for_export" not in html


def test_rejects_manifest_drift_partial_retry_and_reused_tasks(tmp_path):
    old, retry, new = batches(tmp_path)
    manifest = new / "manifest.json"
    original = report.read(manifest)
    changed = report.read(manifest)
    changed["cases"][0]["question"] += " changed"
    write(manifest, changed)
    with pytest.raises(ValueError, match="first manifests differ"):
        compare.audit(old, retry, new)
    write(manifest, original)

    manifest = retry / "manifest.json"
    partial = report.read(manifest)
    removed = partial["cases"].pop()
    write(manifest, partial)
    with pytest.raises(ValueError, match="incomplete old retry"):
        compare.audit(old, retry, new)
    partial["cases"].append(removed)
    write(manifest, partial)
    path = evidence(new, 6)
    r = report.read(path)
    for folder in (old, retry):
        r["task"] = report.read(evidence(folder, 7))["task"]
        write(path, r)
        with pytest.raises(ValueError, match="reused task"):
            compare.audit(old, retry, new)
    partial.pop("parent_sha256")
    write(manifest, partial)
    with pytest.raises(ValueError, match="retry parent"):
        compare.audit(old, retry, new)


def test_rejects_wrong_profile_hints_and_excess_calls_before_replace(tmp_path):
    old, retry, new = batches(tmp_path)
    path = evidence(new, 9)
    out = tmp_path / "comparison"
    compare.publish(old, retry, new, out)
    files = [out.with_suffix(suffix) for suffix in (".html", ".json")]
    originals = [p.read_bytes() for p in files]
    row = report.read(path)
    row["locator"]["unsolved_path"] = "lib.py"
    write(path, row)
    with pytest.raises(ValueError, match="historical hint"):
        compare.publish(old, retry, new, out)
    row["locator"].pop("unsolved_path")
    row.pop("profile")
    write(path, row)
    with pytest.raises(ValueError, match="wrong profile"):
        compare.publish(old, retry, new, out)
    row["profile"] = "grounded-v2"
    row["locator"]["usage"].update(calls=2, reported_calls=2)
    write(path, row)
    with pytest.raises(ValueError, match="call budget"):
        compare.publish(old, retry, new, out)
    assert [p.read_bytes() for p in files] == originals


def test_audits_archives_in_all_three_batches_and_binds_new_holdout(tmp_path):
    old, retry, new = batches(tmp_path)
    for folder, i in ((old, 1), (retry, 3), (new, 41)):
        path = evidence(folder, i).parent / "review.zip"
        raw = path.read_bytes()
        path.write_bytes(evidence(new, 3).parent.joinpath("review.zip").read_bytes())
        with pytest.raises(ValueError):
            compare.audit(old, retry, new)
        path.write_bytes(raw)
    with pytest.raises(ValueError, match="selection.json"):
        compare.audit(old, retry, new, tmp_path / "missing")
