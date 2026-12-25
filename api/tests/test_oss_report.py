"""Offline paired report, using synthetic handoffs and no model or containers."""

import json
import sys
import zipfile

import pytest
from repomind.handoff_archive import read_archive
from repomind.handoff_check import verify
from repomind.sample import SAMPLE_FILES
from repomind.snapshots import digest

from api.tests.test_handoff_check import fixture, modify
from scripts import oss_report as report


def passed(item="slug"):
    return dict(
        id=item,
        docker=dict(independent=True, native=report.NATIVE[item]),
        git_apply=True,
        browser=dict(ok=True),
        derived=True,
        policy="review",
    )


def make_batch(folder, retry, successes):
    rows = []
    for i, case in enumerate(report.CASES):
        item = case["id"]
        sub = folder / item
        sub.mkdir(parents=True)
        # Keep the PR title prefix of the synthetic handoff; vary the task ID.
        task = "abababab" + f"{6 * retry + i:024x}"
        calls = 3 if retry else 2
        row = dict(
            id=item,
            mode="openai",
            task=task,
            model="synthetic",
            base=digest(SAMPLE_FILES),
            project=case["project"],
            issue=case["issue"],
            revision=case["revision"],
            baseline=dict(rejected=True),
            hit_at_1=True,
            elapsed=1,
            stages=["planning", "edit", "repair"][:calls],
            usage=dict(calls=calls, reported_calls=calls, input_tokens=20, output_tokens=5),
            ok=item in successes,
        )
        if row["ok"]:
            raw = modify(
                fixture(remote=True),
                [(("task_id",), task), (("usage",), row["usage"])],
                rehash=True,
            )
            meta = verify(raw)
            row.update(
                **passed(item),
                stage="verified",
                behavior_passed=True,
                archive=meta["archive_sha256"],
                patch=meta["patch_sha256"],
                result=meta["result_revision"],
                context=meta["context_digest"],
            )
            if retry:
                row["candidate_checks"] = [
                    dict(state="independent", patch="0" * 64),
                    dict(state="passed", patch=row["patch"], native=report.NATIVE[item]),
                ]
            report.write(sub / "review.zip", raw)
            report.write(sub / "candidate.patch", read_archive(raw)["change.patch"].encode())
        else:
            row.update(stage="failed", failure="not_reviewable", diagnosis="edit_invalid")
            if retry:
                row["candidate_checks"] = [dict(state="independent", patch="0" * 64)]
        report.write(sub / "report.json", json.dumps(row).encode())
        rows.append(row)
    batch = dict(mode="openai", model_evaluation=True, retry=retry, results=rows)
    report.write(folder / "report.json", json.dumps(batch).encode())
    return batch


def test_offline_report_pairs_all_six_and_keeps_failed_retries(tmp_path, monkeypatch):
    first, repeat, out = (tmp_path / name for name in ("first", "repeat", "scores"))
    make_batch(first, False, {"slug", "mapping"})
    batch = make_batch(repeat, True, {"slug", "month", "wrap"})
    args = ["oss_report.py", str(first), "--repeat", str(repeat), "--out", str(out)]
    monkeypatch.setattr(sys, "argv", args)
    report.main()
    a, b = report.read(out.with_suffix(".json"))
    assert a["delivery_rate"] == 2 / 6 and b["delivery_rate"] == 3 / 6
    assert a["native_executions"] == 21 and b["native_executions"] == 99
    assert b["first_round_rate"] is None
    with zipfile.ZipFile(out.with_suffix(".zip")) as z:
        assert z.read("index.html") == out.with_suffix(".html").read_bytes()
        assert z.read("scores.json") == out.with_suffix(".json").read_bytes()
        assert "新增通过 2 题，退步 1 题" in z.read("index.html").decode()
        assert "repeat/duration/report.json" in z.namelist()
        assert "repeat/slug/review.zip" in z.namelist()

    # Even identical group and per-case edits must agree with the handoff.
    row = batch["results"][0]
    row["usage"]["input_tokens"] += 1
    report.write(repeat / "slug/report.json", json.dumps(row).encode())
    report.write(repeat / "report.json", json.dumps(batch).encode())
    with pytest.raises(ValueError, match="handoff run mismatch"):
        report.main()


@pytest.mark.parametrize(
    "change",
    [
        dict(policy="unknown"),
        dict(policy="block"),
        dict(docker=dict(independent=True, native=True)),
        dict(docker=dict(independent=True, native=2)),
    ],
)
def test_gate_requires_known_policy_and_exact_upstream_count(change):
    with pytest.raises(ValueError, match="missing gate"):
        report.check_pass({**passed(), **change}, False)


@pytest.mark.parametrize("bad", [None, dict(state="scope"), dict(patch="old"), dict(native=True)])
def test_repeat_needs_final_passing_check_for_the_same_patch(bad):
    trial = dict(state="passed", patch="current", native=1)
    row = dict(**passed(), patch="current")
    if bad is not None:
        row["candidate_checks"] = [trial, {**trial, **bad}]
    with pytest.raises(ValueError, match="candidate"):
        report.check_pass(row, True)


@pytest.mark.parametrize("change", [dict(task="a"), dict(task=" "), dict(model=""), dict(base="y")])
def test_pair_rejects_cross_case_reuse_and_mismatches(change):
    a, b, c, d = [dict(task=t, model="one", base="x") for t in "abcd"]
    d.update(change)
    with pytest.raises(ValueError):
        report.check_runs([dict(results=[a, b]), dict(results=[c, d])])


def test_pair_rejects_mixed_models_even_if_each_pair_matches():
    rows = [dict(task=t, model=m, base="x") for t, m in zip("abcd", "1212")]
    with pytest.raises(ValueError, match="mismatched pair"):
        report.check_runs([dict(results=rows[:2]), dict(results=rows[2:])])
