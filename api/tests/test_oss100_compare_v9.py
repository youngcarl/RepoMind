"""Fake release identities and proof bytes only. No network or project archives."""

import json
import zipfile
from collections import Counter

import pytest
from repomind.contract_rules import escalation

from api.tests.test_oss100_compare import digest
from api.tests.test_oss100_compare_v7 import run, summary
from api.tests.test_oss100_compare_v8 import new_run
from scripts import oss100_compare_v9 as trial


def fixture_new():
    batch = new_run()
    batch.update(profile=trial.PROFILE, report_sha256=digest(trial.PROFILE))
    for i, r in enumerate(batch["results"]):
        r.update(profile=trial.PROFILE, contract={})
        if "task" in r:
            r["task"] = digest(("fresh", i))[:32]
        if r["ok"]:
            r["archive"] = digest(("fresh", i, "zip"))
        if not r["execution"]:
            continue
        c = dict(
            bridges=[],
            facets=["interface"],
            baseline=["assertion", "pass"],
            probes=[dict(source=None, sha256=digest((i, index))) for index in (3, 4)],
            rounds=[],
            strategy=None,
        )
        r["contract"] = c
        for t in r["execution"]["rounds"]:
            extra = [["pass", "pass"] for _ in t["results"]]
            if i == 67:
                extra[0] = ["assertion", "pass"]
            elif i == 10:
                extra[0] = ["invalid", "pass"]
            c["rounds"].append(dict(results=extra, prior=t["selected"], selected=t["selected"]))
        if r["challenge"]["strategy"]:
            c["strategy"] = escalation(r["challenge"]["category"], r["execution"], c)
    batch["contract"] = trial.report.contract_summary(batch["results"])
    return batch


def fixtures():
    old = new_run()
    fallback = run(trial.v8.PROFILE, [], set())
    for i in (68, 98):
        old["results"][i] = dict(fallback["results"][i], screening=[], execution={}, challenge={})
    old.update(trial.base.totals(old["results"]))
    old["trace_counts"] = dict(Counter(e["status"] for r in old["results"] for e in r["budget"]))
    past = {
        "v58_first": run("budget-v3", range(67), set()),
        "v59_first": run("semantic-v5", range(65), set()),
        "v60_first": run("screen-v6", range(64), set()),
        "old": run(trial.v7.PROFILE, set(range(65)) | {67, 68, 70, 71}, set()),
    }
    history = dict(
        new_first=summary(old), results=[], probe_grades=dict(graded=72, green=72, green_failed=2)
    )
    for k, batch in past.items():
        history[k if k != "old" else "old_first"] = summary(batch)
    diagnostics = []
    for i, r in enumerate(old["results"]):
        h = {k: trial.v6.summarize(data["results"][i]) for k, data in past.items()}
        grades = []
        for t in r["execution"].get("rounds", []):
            grades.append(
                "passed" if t["hashes"][t["selected"]] == r.get("patch") else "independent"
            )
        history["results"].append(
            dict(
                **h, id=r["id"], execution=r["execution"], grades=grades, new=trial.v6.summarize(r)
            )
        )
        if not r["ok"]:
            diagnostics.append(
                dict(
                    id=r["id"],
                    group="regression" if h["old"]["ok"] else "other",
                    category='格式 "x" <tag>',
                    observation="命中 <img>",
                    hypothesis="未证实 </script><script>bad()</script>",
                    action="新增验证",
                )
            )
    return history, [old], [fixture_new()], diagnostics


@pytest.fixture
def exports(monkeypatch):
    history, old, new, notes = fixtures()
    monkeypatch.setattr(trial.report, "PIN", old[0]["manifest_sha256"])
    monkeypatch.setattr(trial, "HISTORY_PIN", trial.v6.fingerprint(history))
    monkeypatch.setattr(trial, "OLD_PIN", trial.v6.fingerprint(old))
    return history, old, new, notes


def proof(path, new, tamper=None):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("scores.json", json.dumps(new))
        for i, r in enumerate(new[0]["results"]):
            prefix = f"first/{r['id']}/"
            selected = []
            for t in r["execution"].get("rounds", []):
                patch = t["hashes"][t["selected"]]
                selected.append(
                    dict(patch=patch, state="passed" if patch == r.get("patch") else "independent")
                )
            receipt = trial.base.select(r, ("task", "id", "ok"))
            if i == 3 and tamper == "loser":
                selected[0]["patch"] = r["execution"]["rounds"][0]["hashes"][0]
            receipt.update(candidate_checks=selected)
            z.writestr(prefix + "report.json", json.dumps(receipt))
            for key in ("execution", "screening", "contract", "budget", "challenge"):
                z.writestr(
                    prefix + key + ".json", json.dumps(None if i == 3 and tamper == key else r[key])
                )
            if r["ok"]:
                z.writestr(
                    prefix + "review.zip",
                    str(("fresh", i, "zip")) if i != 3 or tamper != "archive" else "other",
                )
                z.writestr(
                    prefix + "candidate.patch",
                    str(("patch", i)) if i != 3 or tamper != "patch" else "other",
                )


def publish(folder, exports):
    files = []
    for k, b in enumerate(exports):
        path = folder / f"input-{k}.json"
        path.write_text(json.dumps(b), encoding="utf8")
        files.append(path)
    evidence = folder / "new.zip"
    proof(evidence, exports[2])
    return trial.publish(*files[:3], folder / "report", diagnostics=files[3], evidence=evidence)


def test_comparison_filters_and_html_escaping(exports, tmp_path):
    data = publish(tmp_path, exports)
    assert data == trial.prior.read(tmp_path / "report.json")
    assert data["versions"] == ["1.1.62", "1.1.63"]
    assert data["paired"]["measurable"] == 98
    assert data["groups"]["regression"]["planned"] == 4
    assert data["groups"]["other"]["planned"] == 26
    assert data["old_signals"]["green_failed"] == data["new_signals"]["green_failed"] == 2
    assert data["new_signals"]["not_green_passed"] == 0
    assert data["new_signals"]["affected"] == 2
    assert data["results"][2]["new_misses"] == [1]
    assert data["extra_signals"]["extra_red"]["independent"] == 1
    assert data["extra_signals"]["extra_unknown"]["passed"] == 1
    assert data["extra_signals"]["five_green"]["independent"] == 1
    page = (tmp_path / "report.html").read_text("utf8")
    assert page.count("<article ") == 100
    assert page.count("待验证假设") == 30
    assert "非独立盲测" in page and "补测不回填" in page and "<script>bad()" not in page
    assert 'data-before="yes"' in page and 'data-after="yes"' in page


@pytest.mark.parametrize(
    "tamper",
    [
        lambda h, a, b, d: h.update(results=[]),
        lambda h, a, b, d: a[0].update(label="retry"),
        lambda h, a, b, d: b.append(b[0]),
        lambda h, a, b, d: b[0].update(profile=trial.v8.PROFILE),
        lambda h, a, b, d: b[0].update(model="unknown"),
        lambda h, a, b, d: b[0].update(index_policy="classic"),
        lambda h, a, b, d: b[0].update(report_sha256=h["v58_first"]["report_sha256"]),
        lambda h, a, b, d: b[0]["results"][1].update(task=h["results"][1]["v60_first"]["task"]),
        lambda h, a, b, d: b[0]["results"][1].update(task=h["results"][1]["old"]["task"]),
        lambda h, a, b, d: b[0]["results"][1].update(task=a[0]["results"][1]["task"]),
        lambda h, a, b, d: b[0]["results"][1].update(archive=a[0]["results"][1]["archive"]),
        lambda h, a, b, d: b[0]["results"][1].update(question="new issue"),
        lambda h, a, b, d: b[0]["results"][1].update(contract=None),
        lambda h, a, b, d: b[0]["results"][1]["contract"]["probes"][0].update(source="mutated"),
        lambda h, a, b, d: b[0]["results"][1]["contract"]["rounds"][0].update(selected=1),
        lambda h, a, b, d: b[0]["results"][1]["contract"]["rounds"][0].update(prior=1),
        lambda h, a, b, d: b[0]["results"][1]["contract"].update(strategy="missing_requirement"),
        lambda h, a, b, d: b[0]["contract"].update(swaps=222),
        lambda h, a, b, d: b[0]["results"][1]["execution"]["rounds"][0].update(selected=1),
        lambda h, a, b, d: b[0]["results"][1]["budget"][2].update(effort="high"),
        lambda h, a, b, d: b[0]["challenge"].update(mutants=33),
        lambda h, a, b, d: b[0].update(delivered=99),
        lambda h, a, b, d: d.pop(),
        lambda h, a, b, d: d[0].update(group="other"),
        lambda h, a, b, d: d[0].update(id=d[1]["id"]),
    ],
)
def test_no_repeat_or_mismatched_run(exports, tamper):
    tamper(*exports)
    h, a, b, d = exports
    with pytest.raises(ValueError):
        trial.compare(h, a, b, diagnostics=d)


@pytest.mark.parametrize(
    "item",
    ["loser", "archive", "patch", "budget", "screening", "execution", "contract", "challenge"],
)
def test_archive_bindings(exports, tmp_path, item):
    h, a, b, d = exports
    data = trial.compare(h, a, b, diagnostics=d)
    path = tmp_path / "new.zip"
    proof(path, b, item)
    with pytest.raises(ValueError):
        trial.link_grades(data, b, path)


def test_round_specific_signals_exclude_missing_verdict():
    turn = dict(results=[["pass"] * 3, ["error"] * 3], selected=0)
    rows = [
        dict(grades=["independent", "upstream"], execution=dict(rounds=[turn, turn])),
        dict(grades=[None, "unavailable"], execution=dict(rounds=[turn, turn])),
    ]
    signals = trial.audit_signals(rows, dict(graded=2, green=2, green_failed=2), "flags")
    assert rows[0]["flags"] == [1, 2] and rows[1]["flags"] == []
    assert (
        signals["affected"]
        == signals["repeated"]
        == signals["independent"]
        == signals["upstream"]
        == 1
    )
