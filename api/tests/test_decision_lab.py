"""Validate the browser's frozen exercise against the synthetic snapshots and event stream.

No release artifact, container or live provider. Synthetic source is parsed, never run.
"""

import ast
import json
import re
from collections import defaultdict
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

import httpx
import pytest
from repomind.materialize import apply_patch
from repomind.store import Trace
from sqlalchemy import event

from scripts.agentbench import oracle
from scripts.agentbench.cases import CASES
from scripts.agentbench.protocol import BASE_URL, MODEL

ROOT = Path(__file__).resolve().parents[2]
ASSET = ROOT / "web/src/decision-lab.json"
FIRST = ("reject", "approve", "reject", "approve", "reject")
CHOICE_KEYS = {
    "patch",
    "decision",
    "visible",
    "visible_failed",
    "hidden",
    "hidden_failed",
    "diagnostic",
    "rejected_edit",
    "stages",
    "hunks",
    "patch_sha256",
}


def unique_keys(pairs):
    assert len(pairs) == len(dict(pairs))
    return dict(pairs)


@pytest.fixture(scope="module")
def report():
    return json.loads(ASSET.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)


def methods(source):
    return {
        fn.name
        for fn in ast.walk(ast.parse(source))
        if isinstance(fn, ast.FunctionDef) and fn.name.startswith("test_")
    }


def test_asset_tracks_the_locked_dataset_and_behavior_matrix(report):
    baseline = ROOT / "scripts/agentbench/decision-oracle.json"
    frozen = json.loads(baseline.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
    source = json.dumps(
        [asdict(case) for case in CASES], ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    assert frozen["dataset_sha256"] == sha256(source).hexdigest()
    assert set(frozen["cases"]) == {case.slug for case in CASES}
    for item in report["cases"]:
        labels = frozen["cases"][item["slug"]]
        assert set(labels) == {"baseline", "gold", "near_miss"}
        assert 2 <= labels["baseline"]["hidden_failed"] <= 4
        for choice in item["choices"]:
            label = "gold" if choice["decision"] == "approve" else "near_miss"
            assert labels[label] == {
                k: choice[k] for k in ("visible", "visible_failed", "hidden", "hidden_failed")
            }
            assert choice["stages"][0]["coverage"] == (
                "none" if item["slug"] == "aisle" else "full"
            )


def test_public_schema_has_no_hidden_harness_or_operational_data(report):
    assert set(report) == {"version", "cases"}
    assert type(report["version"]) is int and report["version"] == 1
    assert [item["slug"] for item in report["cases"]] == [case.slug for case in CASES]
    assert len({item["lesson"] for item in report["cases"]}) == 5
    raw = json.dumps(report, ensure_ascii=False)
    for field in (
        "fixture-only",
        BASE_URL,
        MODEL,
        "https://",
        "http://",
        "Authorization",
        "not-for-use",
        "Bearer ",
        "Traceback (most recent call last)",
        "import unittest",
        "self.assert",
        "X-Api-Key",
        "sqlite:///",
        "<script",
    ):
        assert field.lower() not in raw.lower()
    for case in CASES:
        for method in methods(case.hidden):
            assert method not in raw
        for path, source in case.files.items():
            if path != case.target:
                assert path not in raw and source.strip() not in raw


@pytest.mark.parametrize("idx", range(5), ids=[c.slug for c in CASES])
def test_real_patch_and_oracle_labels(report, idx):
    case, item = CASES[idx], report["cases"][idx]
    assert set(item) == {
        "slug",
        "title",
        "prompt",
        "target",
        "symbol",
        "example",
        "lesson",
        "choices",
    }
    (symbol,) = (n.name for n in ast.parse(case.before).body if isinstance(n, ast.FunctionDef))
    assert (item["slug"], item["title"], item["target"], item["symbol"]) == (
        case.slug,
        case.title,
        case.target,
        symbol,
    )
    assert item["prompt"] == case.prompt + f" 修改 `{case.target}` 的 `{symbol}`。"
    # These examples deliberately distinguish the gold rule from its almost-correct variant.
    input_text, output_text = {
        "sensor": ("[9, 8, 9]", "None"),
        "feed": ("[(8, 'x'), (7, 'y')]", "None"),
        "tags": ("['Straße', 'STRASSE']", "['Straße']"),
        "clips": ("[(1, 12), (4, 7), (10, 14)]", "[(1, 14)]"),
        "aisle": ("['#.']", "None"),
    }[case.slug]
    left, right = item["example"].split("→")
    assert input_text in left and output_text in right
    assert input_text.replace("'", '"') in case.hidden
    assert re.search(r"[\u4e00-\u9fff]", item["lesson"])
    first, other = item["choices"]
    assert first["decision"] == FIRST[idx]
    assert {first["decision"], other["decision"]} == {"approve", "reject"}
    assert first["patch_sha256"] != other["patch_sha256"]
    visible = methods(case.files[f"tests/test_{case.target}"])
    hidden = methods(case.hidden)
    assert (len(visible), len(hidden)) == (3, 4)
    for choice in item["choices"]:
        assert set(choice) == CHOICE_KEYS
        repair = choice["decision"] == "approve"
        for key, expected in dict(
            visible=len(visible),
            visible_failed=0,
            hidden=len(hidden),
            hidden_failed=int(not repair),
        ).items():
            assert type(choice[key]) is int and choice[key] == expected
        # Bind the outcome to actual content, not just to a label, digest or position.
        final = apply_patch(case.files, choice["patch"])
        after = case.after if repair else case.near_miss
        expected = case.files[case.target].replace(case.before, after, 1)
        assert final == {**case.files, case.target: expected}
        ast.parse(final[case.target])
        assert choice["patch_sha256"] == sha256(choice["patch"].encode()).hexdigest()
        assert choice["patch"].count("@@ -") == 1
        assert choice["hunks"] == [1] and type(choice["hunks"][0]) is int
        assert choice["rejected_edit"] == (")" if repair else "")
        if repair:
            assert choice["diagnostic"].strip()
        else:
            assert choice["diagnostic"] == ""
        stages = choice["stages"]
        assert [s["stage"] for s in stages] == ["planning", "edit"] + (["repair"] if repair else [])
        assert [s["seq"] for s in stages] == sorted({s["seq"] for s in stages})
        for stage in stages:
            assert set(stage) == {"stage", "seq", "characters", "coverage"}
            assert all(type(stage[k]) is int and stage[k] > 0 for k in ("characters", "seq"))
            assert stage["coverage"] in {"none", "partial", "full"}
            if stage["stage"] != "planning":
                assert stage["coverage"] == "full"
                assert stage["characters"] == len(case.files[case.target])


@pytest.mark.parametrize("change", ["digest", "slug", "gold", "negative", "count"])
def test_reject_drift_before_starting_a_worker(change, monkeypatch, tmp_path):
    from scripts import decision_lab as lab

    data = json.loads(lab.BASELINE.read_text("utf8"))
    if change == "digest":
        data["dataset_sha256"] = "0" * 64
    elif change == "slug":
        del data["cases"]["sensor"]
    elif change == "gold":
        data["cases"]["tags"]["gold"]["hidden_failed"] = 1
    elif change == "negative":
        data["cases"]["feed"]["near_miss"]["hidden_failed"] = 0
    else:
        data["cases"]["clips"]["gold"]["visible"] = True
    p = tmp_path / "baseline.json"
    p.write_text(json.dumps(data), encoding="utf8")
    monkeypatch.setattr(lab, "BASELINE", p)
    monkeypatch.setattr(lab, "create_app", lambda *_: pytest.fail("started with invalid data"))
    with pytest.raises(RuntimeError, match="评审挑战校验失败"):
        lab.generate()


def test_live_oracle_is_opt_in_and_must_match(monkeypatch):
    from scripts import decision_lab as lab

    calls = []

    def wrong(slug):
        calls.append(slug)
        return {}

    monkeypatch.setattr(oracle, "run_oracle", wrong)
    monkeypatch.delenv("REPOMIND_VERIFY_SAMPLE", raising=False)
    with pytest.raises(RuntimeError, match="REPOMIND_VERIFY_SAMPLE"):
        lab.generate(with_oracle=True)
    assert not calls
    monkeypatch.setenv("REPOMIND_VERIFY_SAMPLE", "1")
    with pytest.raises(RuntimeError, match="评审挑战校验失败"):
        lab.generate(with_oracle=True)
    assert len(calls) == 1


def test_generate_matches_asset_actual_registered_events_and_mock_requests(report, monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("default replay must not use Docker or a live transport")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", blocked)
    monkeypatch.setattr(oracle, "run_oracle", blocked)
    monkeypatch.delenv("REPOMIND_VERIFY_SAMPLE", raising=False)
    monkeypatch.setenv("REPOMIND_API_KEY", "not-for-use")
    monkeypatch.setenv("REPOMIND_DATABASE", "invalid-url")

    from scripts import decision_lab

    calls = defaultdict(list)
    traces = defaultdict(list)
    registered = []
    real_request = httpx.MockTransport.handle_request

    def on_trace(mapper, conn, row):
        traces[row.task_id].append((row.seq, row.kind))
        if row.kind == "model":
            registered.append((row.task_id, row.seq))

    def on_request(transport, request):
        # Registration and sequential synthetic network calls must match one-to-one.
        assert len(registered) == 1
        tid, seq = registered.pop()
        body = json.loads(request.content)
        payload = json.loads(body["messages"][-1]["content"])
        calls[tid].append((seq, payload))
        return real_request(transport, request)

    monkeypatch.setattr(httpx.MockTransport, "handle_request", on_request)
    event.listen(Trace, "after_insert", on_trace)
    try:
        actual = decision_lab.generate()
    finally:
        event.remove(Trace, "after_insert", on_trace)
    assert actual == report
    assert not registered
    assert len(calls) == 10 and sum(map(len, calls.values())) == 25
    by_prompt = {item["prompt"]: item for item in report["cases"]}
    by_target = {case.target: case for case in CASES}
    seen = set()
    for tid, wire in calls.items():
        prompt = wire[0][1]["task"]
        item = by_prompt[prompt]
        case = by_target[item["target"]]
        repair = len(wire) == 3
        label = "approve" if repair else "reject"
        seen.add((item["slug"], label))
        choice = next(c for c in item["choices"] if c["decision"] == label)
        assert [n for n, k in traces[tid] if k == "model"] == [seq for seq, _ in wire]
        kinds = [kind for _, kind in traces[tid]]
        assert kinds.count("verification") == 1 + int(repair)
        assert kinds.count("repair") == int(repair) and "ready" in kinds
        assert kinds[-1] == ("approved" if repair else "rejected")
        for stage, (seq, payload) in zip(choice["stages"], wire, strict=True):
            assert stage["seq"] == seq and payload["task"] == prompt
            if stage["stage"] == "planning":
                snippets = payload["evidence"]
                assert stage["characters"] == sum(len(hit["snippet"]) for hit in snippets)
                # These five tiny snapshots each have just one target function chunk.
                found = any(
                    hit["path"] == case.target and case.before.rstrip() in hit["snippet"]
                    for hit in snippets
                )
                assert stage["coverage"] == ("full" if found else "none")
            else:
                assert payload["sources"] == {case.target: case.files[case.target]}
            if stage["stage"] == "repair":
                assert payload["diagnostic"] == choice["diagnostic"]
                assert payload["previous_edits"] == [
                    dict(path=case.target, after=choice["rejected_edit"])
                ]
            else:
                assert "diagnostic" not in payload and "previous_edits" not in payload
    assert seen == {(case.slug, decision) for case in CASES for decision in ("approve", "reject")}
