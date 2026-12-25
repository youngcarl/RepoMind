"""Fresh full runs must be separate from selective followups and outage records."""

import io
import json
import sys
import zipfile

import pytest
from repomind import benchmark_profile as matrix

from api.tests.test_oss_report import make_batch
from scripts import oss_bench as bench
from scripts import oss_report as report


def test_matrix_template_has_no_oracle_and_preserves_public_question():
    for c in report.CASES:
        rendered = matrix.make_prompt(c["question"])
        assert rendered.startswith(c["question"]) and len(rendered) <= 1500
        assert all(c[k] not in rendered for k in ("target", "revision", "issue", "sha256"))
        assert len(matrix.profile_digest(c["question"])) == 64
    with pytest.raises(ValueError, match="budget"):
        matrix.make_prompt("x" * 1500)


def test_ambiguous_anchors_give_index_but_not_source():
    files = {"a": "xxxx privateToken"}
    good = {"path": "a", "before": "priv"}
    assert not matrix.anchor_hint(files, files, [good])
    hint = matrix.anchor_hint(files, files, [good, dict(good, before="xxx")])
    assert "#2" in hint and "ambiguous" in hint and "privateToken" not in hint
    hint = matrix.anchor_hint(files, {"a": "xxxx"}, [good])
    assert "#1" in hint and "missing" in hint and "privateToken" not in hint


@pytest.mark.parametrize(
    "options",
    [
        {"mode": "reference"},
        {"retry": False},
        {"only": ["slug"]},
        {"strategy": "contract"},
        {"matrix_model": "unknown"},
    ],
)
def test_trial_cannot_enter_other_modes_or_shrink_denominator(options):
    settings = dict(mode="openai", retry=True, matrix_model=matrix.MODELS[0])
    with pytest.raises(RuntimeError, match="invalid_matrix_run"):
        bench.run(**{**settings, **options})


def make_trial(folder, *, timeout=False, model="gpt-5.4"):
    batch = make_batch(folder, True, set())
    for ix, (r, c) in enumerate(zip(batch["results"], report.CASES, strict=True)):
        r.update(
            profile=matrix.PROFILE,
            model=model,
            task=f"{folder.name}-{ix}",
            prompt_sha256=matrix.profile_digest(c["question"]),
        )
        if timeout and ix == 0:
            r.update(
                diagnosis="provider_timeout",
                stages=["planning"],
                candidate_checks=[],
                usage=dict(calls=1, reported_calls=0, input_tokens=0, output_tokens=0),
            )
        report.write(folder / r["id"] / "report.json", json.dumps(r).encode())
    batch.update(
        planned=6,
        attempted=6,
        delivered=0,
        billing_reported_calls=15 if timeout else 18,
        behavior_rate=None if timeout else 0,
        delivery_rate=None if timeout else 0,
    )
    report.write(folder / "report.json", json.dumps(batch).encode())
    return batch


def test_trials_keep_network_outage_and_true_zero_distinct(tmp_path, monkeypatch):
    a, b, c, d, out = [tmp_path / s for s in ("first", "repeat", "trial1", "trial2", "report")]
    make_batch(a, False, set())
    make_batch(b, True, set())
    make_trial(c, timeout=True)
    make_trial(d, model="gpt-4.1-mini")
    args = [
        "oss_report",
        str(a),
        "--repeat",
        str(b),
        "--trial",
        str(c),
        "--trial",
        str(d),
        "--out",
        str(out),
    ]
    monkeypatch.setattr(sys, "argv", args)
    report.main()
    rows = report.read(out.with_suffix(".json"))
    assert [r["delivery_rate"] for r in rows] == [0, 0, None, 0]
    assert rows[2]["unmeasured"] == ["slug"]
    html = out.with_suffix(".html").read_text("utf8")
    assert "连接异常 · 缺测" in html and "T02 · gpt-4.1-mini" in html
    with zipfile.ZipFile(out.with_suffix(".zip")) as archive:
        assert len(archive.namelist()) == len(set(archive.namelist()))
        assert "trial-1/slug/report.json" in archive.namelist()
        assert "trial-2/slug/report.json" in archive.namelist()
    monkeypatch.setattr(sys, "argv", args + ["--repeat", str(b)])
    with pytest.raises(ValueError, match="use --trial"):
        report.main()


@pytest.mark.parametrize(
    "fault", ["profile", "prompt_sha256", "model", "totals", "unknown", "billing"]
)
def test_invalid_trial_is_not_a_missing_observation(tmp_path, fault):
    data = make_trial(tmp_path, timeout=True)
    r = data["results"][0]
    if fault == "totals":
        data["delivery_rate"] = 1
    elif fault == "unknown":
        r["diagnosis"] = "internal_error"
    elif fault == "billing":
        data["billing_reported_calls"] += 1
    else:
        r[fault] = "bad"
    report.write(tmp_path / r["id"] / "report.json", json.dumps(r).encode())
    report.write(tmp_path / "report.json", json.dumps(data).encode())
    with zipfile.ZipFile(io.BytesIO(), "w") as z, pytest.raises(ValueError):
        report.audit(tmp_path, True, z, trial=1)


@pytest.mark.parametrize(
    ("state", "text"),
    [("upstream", "上游回归未通过"), ("independent", "独立测试未通过"), ("scope", "超出改动范围")],
)
def test_specific_failure_and_final_invalid_edit(state, text):
    row = dict(ok=False, diagnosis="test_failed", candidate_checks=[{"state": state}])
    assert report.outcome(row) == text
    assert report.outcome(dict(row, diagnosis="edit_invalid")) == "修正补丁无效"


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16"])
@pytest.mark.parametrize("prefix", ["", "OPENAI_API_KEY1=", "OPENAI_API_KEY=", "OPENAI_API_KEY=\t"])
def test_explicit_file_is_one_value_only(tmp_path, monkeypatch, encoding, prefix, capsys):
    path = tmp_path / "input.txt"
    dummy = "sk-" + "x" * 40
    path.write_text(prefix + dummy + "\n", encoding)
    monkeypatch.setenv("OPENAI_API_KEY", "unused")
    assert bench.file_key(path) == dummy
    assert capsys.readouterr() == ("", "")
    monkeypatch.setattr(bench, "BASE_URL", "https://fixture.invalid")
    with pytest.raises(SystemExit, match="Unexpected"):
        bench.file_key(path)


@pytest.mark.parametrize(
    "extra", ["\nINSTRUCTION=value", "\nOPENAI_API_KEY=", " " * 2 + "do it", "z" * 5000]
)
def test_mixed_key_file_rejected_without_echo(tmp_path, extra, capsys):
    dummy = "sk-" + "x" * 40
    path = tmp_path / "input.txt"
    path.write_text(dummy + extra, "utf8")
    with pytest.raises(SystemExit, match="Invalid key file") as caught:
        bench.file_key(path)
    assert dummy not in str(caught.value) and capsys.readouterr() == ("", "")


def test_recovery_binds_only_a_truncated_edit_and_rejects_cross_batch(tmp_path):
    parent, new = tmp_path / "parent", tmp_path / "child"
    seed = make_trial(parent)
    row = seed["results"][4]
    row.update(diagnosis="provider_truncated", stages=["planning", "edit"], candidate_checks=[])
    row["usage"].update(calls=2, reported_calls=2)
    seed["billing_reported_calls"] = 17
    report.write(parent / "decimal" / "report.json", json.dumps(row).encode())
    report.write(parent / "report.json", json.dumps(seed).encode())
    tasks = bench.recovery_tasks(parent)
    assert tasks == {"decimal": row["task"]}
    subset = make_trial(new)
    child = subset["results"][4]
    child["recovery_of"] = row["task"]
    subset.update(planned=1, attempted=1, results=[child], billing_reported_calls=3)
    report.write(new / "decimal" / "report.json", json.dumps(child).encode())
    report.write(new / "report.json", json.dumps(subset).encode())
    with zipfile.ZipFile(io.BytesIO(), "w") as archive:
        attempt = report.audit(new, True, archive, recovery=tasks)
        assert attempt["label"] == "recovery" and attempt["attempted"] == 1
        assert "不回填" in report.recovery_panel([attempt])
        with pytest.raises(ValueError, match="wrong recovery parent"):
            report.audit(new, True, archive, recovery={"decimal": "unrelated"})
        with pytest.raises(ValueError, match="not an independent run"):
            report.audit(new, True, archive, trial=1)
    assert (
        report.recoverable(
            dict(seed, results=[dict(r, model="gpt-4.1-mini") for r in seed["results"]])
        )
        == {}
    )


@pytest.mark.parametrize(
    "opts", [dict(only=["slug"]), dict(matrix_model="gpt-4.1-mini"), dict(retry=False)]
)
def test_recovery_scope_cannot_be_user_selected(tmp_path, opts):
    cfg = dict(mode="openai", retry=True, matrix_model="gpt-5.4", recover=tmp_path)
    with pytest.raises(RuntimeError, match="invalid_"):
        bench.run(**{**cfg, **opts})
