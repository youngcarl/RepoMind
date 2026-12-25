"""Keep official followups, engineering deliveries and the two paired runs disjoint."""

import io
import json
import sys
import zipfile

import pytest

from api.tests.test_oss_report import make_batch
from scripts import oss_followup as follow
from scripts import oss_report as report


def schedule(folder):
    batch = make_batch(folder, True, {"slug", "mapping"})
    for r in batch["results"]:
        r["model"] = follow.bench.MODEL
    batch.update(planned=6, attempted=6, delivery_rate=2 / 6, behavior_rate=2 / 6)
    return batch


def test_followups_are_bounded_and_skip_resolved_cases(tmp_path, monkeypatch):
    batch = schedule(tmp_path)
    path = tmp_path / "report.json"
    report.write(path, json.dumps(batch).encode())
    calls = []
    monkeypatch.setattr(follow, "credential", lambda prompt: "dummy")

    def invoke(mode, key, *, only, retry, strategy):
        assert mode == "openai" and key == "dummy" and retry is True
        calls.append((only, strategy))
        rows = []
        for item in only:
            solved = item != "month" or strategy == "invariants"
            template = batch["results"][0 if solved else 1]
            case = next(c for c in report.CASES if c["id"] == item)
            rows.append(
                {
                    **template,
                    **{k: case[k] for k in ("project", "issue", "revision", "id")},
                    "model": follow.bench.FOLLOWUP_MODEL,
                    "strategy": strategy,
                    "task": f"{strategy}-{item}",
                }
            )
        rate = sum(r["ok"] for r in rows) / len(rows)
        result = dict(
            batch,
            results=rows,
            planned=len(rows),
            attempted=len(rows),
            delivery_rate=rate,
            behavior_rate=rate,
        )
        assert follow.unresolved(result, only) == (["month"] if strategy == "contract" else [])
        return result

    monkeypatch.setattr(follow.bench, "run", invoke)
    monkeypatch.setattr(sys, "argv", ["followup", str(tmp_path), "--passes", "2"])
    assert follow.main() == 0
    assert calls == [
        (["duration", "wrap", "month", "decimal"], "contract"),
        (["month"], "invariants"),
    ]
    assert report.read(path) == batch


@pytest.mark.parametrize("bad", ["missing", "duplicate", "different", "http", "external", "count"])
def test_followup_aborts_before_a_request(tmp_path, bad):
    batch = schedule(tmp_path)
    rows = batch["results"]
    if bad == "missing":
        rows.pop()
    elif bad == "duplicate":
        rows[-1] = rows[0]
    elif bad == "different":
        rows[0]["revision"] = "different"
    elif bad == "http":
        rows[1]["http"] = 429
    elif bad == "external":
        batch.update(model_evaluation=False, mode="external")
    else:
        batch["behavior_rate"] = 1
    with pytest.raises(RuntimeError):
        follow.unresolved(batch, follow.IDS, initial=True)


@pytest.mark.parametrize("bad", ["missing", "blank", "padded", "number", "duplicate", "strategy"])
def test_invalid_repeat_stops_before_credentials(tmp_path, monkeypatch, bad):
    batch = schedule(tmp_path)
    rows = batch["results"]
    if bad == "strategy":
        rows[0]["strategy"] = "contract"
    elif bad == "missing":
        rows[0].pop("task")
    else:
        rows[0]["task"] = {
            "blank": " ",
            "padded": " task ",
            "number": 7,
            "duplicate": rows[1]["task"],
        }[bad]
    report.write(tmp_path / "report.json", json.dumps(batch).encode())
    monkeypatch.setattr(sys, "argv", ["followup", str(tmp_path), "--prompt"])
    monkeypatch.setattr(follow, "credential", lambda prompt: pytest.fail("credential requested"))
    monkeypatch.setattr(follow.bench, "run", lambda *a, **kw: pytest.fail("run requested"))
    with pytest.raises(
        RuntimeError, match="unexpected_strategy" if bad == "strategy" else "invalid_task"
    ):
        follow.main()


@pytest.mark.parametrize(
    "bad", ["repeat_id", "contract_id", "duplicate", "missing", "mixed", "wrong"]
)
def test_followup_rejects_reuse_and_wrong_strategy(tmp_path, monkeypatch, bad):
    original = schedule(tmp_path)
    report.write(tmp_path / "report.json", json.dumps(original).encode())
    monkeypatch.setattr(sys, "argv", ["followup", str(tmp_path), "--passes", "2"])
    monkeypatch.setattr(follow, "credential", lambda prompt: "dummy")
    calls = []

    def invoke(mode, key, *, only, retry, strategy):
        calls.append(strategy)
        rows = [
            dict(r, task=strategy + r["id"], strategy=strategy, model=follow.bench.FOLLOWUP_MODEL)
            for r in original["results"]
            if r["id"] in only
        ]
        if bad == "repeat_id":
            rows[0]["task"] = original["results"][0]["task"]
        elif bad == "contract_id" and strategy == "invariants":
            rows[0]["task"] = "contract" + rows[-1]["id"]
        elif bad == "duplicate":
            rows[0]["task"] = rows[-1]["task"]
        elif bad == "missing":
            rows[0].pop("strategy")
        elif bad == "mixed":
            rows[0]["strategy"] = "invariants"
        elif bad == "wrong":
            for r in rows:
                r["strategy"] = "invariants"
        return dict(
            original,
            results=rows,
            planned=len(rows),
            attempted=len(rows),
            behavior_rate=0,
            delivery_rate=0,
        )

    monkeypatch.setattr(follow.bench, "run", invoke)
    expected = {
        "repeat_id": "reused_task",
        "contract_id": "reused_task",
        "duplicate": "invalid_task",
    }
    with pytest.raises(RuntimeError, match=expected.get(bad, "wrong_strategy")):
        follow.main()
    assert calls == (["contract", "invariants"] if bad == "contract_id" else ["contract"])


def test_supplied_patches_cannot_enter_remote_mode_or_reference(tmp_path):
    for mode in ("reference", "openai"):
        with pytest.raises(RuntimeError, match="invalid_patch_mode"):
            follow.bench.run(mode, patch_dir=tmp_path)
    with pytest.raises(RuntimeError, match="invalid_patch_mode"):
        follow.bench.run("external")
    with pytest.raises(RuntimeError, match="invalid_selection"):
        follow.bench.run("openai", only=["wrap", "wrap"])
    with pytest.raises(RuntimeError, match="invalid_followup"):
        follow.bench.run(
            "external", patch_dir=tmp_path, only=["month"], retry=True, strategy="contract"
        )


def test_followup_only_counts_originally_failed_subset(tmp_path):
    first, repeat, retry = (tmp_path / label for label in ("one", "two", "three"))
    make_batch(first, False, {"slug", "mapping"})
    make_batch(repeat, True, {"slug", "mapping"})
    raw = make_batch(retry, True, set())
    raw["results"] = raw["results"][1:-1]
    for row in raw["results"]:
        row.update(task="new-" + row["task"], strategy="contract")
        report.write(retry / row["id"] / "report.json", json.dumps(row).encode())
    report.write(retry / "report.json", json.dumps(raw).encode())
    pending = ["duration", "wrap", "month", "decimal"]
    with zipfile.ZipFile(io.BytesIO(), "w") as archive:
        pair = [report.audit(first, False, archive), report.audit(repeat, True, archive)]
        extra = report.audit(retry, True, archive, pending=pending, iteration=1)
        report.check_followups(pair, [extra])
        html = report.render(pair, [extra])
        assert "0 / 4" in html and "33.3%" in html and extra["first_round_rate"] is None
        with pytest.raises(ValueError, match="complete official"):
            report.audit(retry, True, archive, pending=pending[:-1], iteration=1)
        with pytest.raises(ValueError, match="wrong strategy"):
            report.audit(retry, True, archive, pending=pending, iteration=2)
        with pytest.raises(ValueError, match="not a paired"):
            report.audit(retry, True, archive)
        extra["results"][0]["task"] = pair[0]["results"][1]["task"]
        with pytest.raises(ValueError, match="invalid task"):
            report.check_followups(pair, [extra])


def test_followup_prompt_has_no_solution_or_private_data():
    for case in follow.bench.box.CASES:
        for hint in follow.bench.FOLLOWUP_HINTS.values():
            prompt = case["question"] + follow.bench.PROMPT_SUFFIX + hint
            assert len(prompt) <= 1500
            assert case["target"] not in prompt and case["revision"] not in prompt
            assert case["issue"] not in prompt
