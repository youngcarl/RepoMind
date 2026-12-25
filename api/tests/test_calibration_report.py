"""Offline replay audit with synthetic 20/20/100 inputs only."""

import json
from copy import deepcopy

import pytest

from api.tests.test_oss100_compare import digest
from api.tests.test_oss100_compare_v10 import judge_run
from scripts import oss100_calibration_report_v10 as trial

PASS = ["pass"] * 7
ABSENT = ["invalid"] * 7


def replay(suite, i):
    if not suite["execution"]:
        return dict(
            id=suite["id"],
            control_sha=suite["control_sha"],
            scores=[0] * 7,
            baseline=ABSENT[:],
            reference=ABSENT[:],
            old=None,
        )
    row = dict(
        id=suite["id"],
        control_sha=suite["control_sha"],
        scores=suite["judge"]["scores"][:],
        baseline=sum((suite[k]["baseline"] for k in ("execution", "contract", "judge")), []),
        reference=PASS[:],
        old=None,
    )
    if i < 20:
        row["old"] = dict(rounds=[2], patch_sha256=digest(("old", i)), states=PASS[:])
    if i == 0:
        row["old"]["states"][5] = "assertion"
    if i == 1:
        row["reference"][5] = "exception"
    if i == 2:
        row["old"]["states"][0] = "exception"
        row["reference"][1] = "assertion"
    if i == 3:
        row["old"]["states"][5] = "invalid"
    if i == 4:
        row["reference"][5] = "error"
    return row


def pre(doc, batch, phase):
    sealed = []
    rows = deepcopy(doc["results"][:20])
    for row, src in zip(rows, batch["results"][:20], strict=True):
        suite = {
            k: deepcopy(src[k])
            for k in ("execution", "contract", "judge", "challenge", "id", "sha256")
        }
        for k in ("execution", "contract", "judge", "challenge"):
            suite[k]["rounds"] = []
        suite["usage"] = []
        suite["judge"]["scores"] = trial.historical_weights(suite, phase)
        row["scores"] = suite["judge"]["scores"][:]
        sealed.append(suite)
    return dict(
        doc,
        label="pre_registered",
        proof=trial.pin(sealed),
        sealed=sealed,
        results=rows,
        summary=trial.summarize(rows),
    )


@pytest.fixture
def exports(monkeypatch):
    batch = judge_run()
    rows = [replay(r, i) for i, r in enumerate(batch["results"])]
    post = dict(
        label="post_score_only",
        model=batch["model"],
        manifest=batch["manifest_sha256"],
        proof=batch["report_sha256"],
        results=rows,
        summary=trial.summarize(rows),
    )
    a, b = (pre(post, batch, k) for k in ("a", "b"))
    if a["proof"] == b["proof"]:
        b["sealed"][0]["usage"] = [{"stage": "plan"}]
        b["proof"] = trial.pin(b["sealed"])
    monkeypatch.setattr(trial.paired.report, "PIN", post["manifest"])
    monkeypatch.setattr(trial, "CONTROLS", trial.pin([(r["id"], r["control_sha"]) for r in rows]))
    monkeypatch.setattr(
        trial,
        "PATCHES",
        trial.pin(
            [(r["id"], r["old"]["rounds"], r["old"]["patch_sha256"]) for r in rows if r["old"]]
        ),
    )
    monkeypatch.setattr(trial, "CASES", trial.pin([(r["id"], r["sha256"]) for r in a["sealed"]]))
    monkeypatch.setattr(trial, "PINS", {"a": trial.pin(a), "b": trial.pin(b)})
    return a, b, post, [batch]


def save(folder, exports):
    files = [
        folder / name for name in ("A.json", "B.json", "post.json", "RepoMind-v1.1.64-Sol100.json")
    ]
    for f, v in zip(files, exports, strict=True):
        f.write_text(json.dumps(v), encoding="utf8")
    return files


def test_publish_report(tmp_path, exports):
    files = save(tmp_path, exports)
    out = tmp_path / "report"
    data = trial.publish(*files[:3], out)
    assert data == json.loads(out.with_suffix(".json").read_bytes())
    assert list(data["trials"]) == ["a", "b", "post"]
    post = data["trials"]["post"]
    stats = post["summary"]
    assert stats["old_patches"] == 20
    assert stats["detected"] == stats["reverse_patches"] == 2
    assert stats["preferred_reference"] == stats["preferred_wrong"] == 1
    assert stats["assertion_detected"] == stats["trusted_detected"] == stats["net_clean"] == 1
    assert stats["reference_error"] == 1
    assert stats["references"] == 100 and post["matched"]["references"] == 20
    assert sum(x["total"] for x in post["bands"].values()) == 700
    assert all(x["total"] == 100 for x in post["channels"].values())
    slot = post["channels"]["竞争解释"]
    assert slot["hits"] == slot["reverse"] == slot["trusted_red"] == slot["trusted_unknown"] == 1
    assert data["results"][0]["trials"]["a"]["hits"] == [6]
    assert data["results"][1]["trials"]["post"]["reverse"] == [6]
    assert data["results"][2]["trials"]["post"]["hits"] == [1]
    assert data["results"][2]["trials"]["post"]["reverse"] == [2]
    assert data["results"][3]["trials"]["post"]["hits"] == []
    assert data["results"][4]["trials"]["post"]["high_errors"] == []
    assert list(data["results"][20]["trials"]) == ["post"]
    html = out.with_suffix(".html").read_text("utf8")
    assert html.count('class="case"') == 100 and html.count('data-old="1"') == 20
    assert "不是盲测" in html and "不能回填" in html
    assert "<script>bad()" not in html
    assert "sealed" not in json.dumps(data)


@pytest.mark.parametrize(
    "alter",
    [
        lambda a, b, c, d: a.update(proof=b["proof"]),
        lambda a, b, c, d: b.update(label="post_score_only"),
        lambda a, b, c, d: b["summary"].update(detected=True),
        lambda a, b, c, d: b["results"][0].update(reference=["pass"] * 6),
        lambda a, b, c, d: a["sealed"][0].update(id="changed"),
        lambda a, b, c, d: a["results"][0]["old"].update(patch_sha256=digest("other")),
        lambda a, b, c, d: c["results"][0]["old"].update(rounds=[1]),
        lambda a, b, c, d: c["results"][1].update(old=None),
        lambda a, b, c, d: c["results"][2].update(old=a["results"][1]["old"]),
        lambda a, b, c, d: c["results"][3].update(control_sha=digest("wrong")),
        lambda a, b, c, d: c["results"][10].update(id=c["results"][0]["id"]),
        lambda a, b, c, d: c["results"].reverse(),
        lambda a, b, c, d: c["results"].pop(),
        lambda a, b, c, d: c.update(sealed=a["sealed"]),
        lambda a, b, c, d: c.update(proof=digest("wrong")),
        lambda a, b, c, d: c.update(model="OTHER"),
        lambda a, b, c, d: c["summary"].update(reverse_pairs=77),
        lambda a, b, c, d: c["results"][0]["baseline"].__setitem__(1, "missing"),
        lambda a, b, c, d: c["results"][0]["scores"].__setitem__(0, False),
        lambda a, b, c, d: c["results"][0]["scores"].__setitem__(0, 101),
        lambda a, b, c, d: c["results"][0]["scores"].__setitem__(0, 1),
        lambda a, b, c, d: c["results"][0]["old"]["states"].__setitem__(0, "missing"),
        lambda a, b, c, d: d[0].update(profile="contract-v9"),
        lambda a, b, c, d: d[0]["results"][0]["judge"]["scores"].__setitem__(0, 1),
    ],
)
def test_bad_inputs_fail_closed(exports, alter):
    alter(*exports)
    with pytest.raises(ValueError):
        trial.build(*exports)


def test_reweighted_seal_rejected(monkeypatch, exports):
    a = exports[0]
    a["results"][0]["scores"][0] = 1
    a["sealed"][0]["judge"]["scores"][0] = 1
    a["proof"] = trial.pin(a["sealed"])
    monkeypatch.setitem(trial.PINS, "a", trial.pin(a))
    with pytest.raises(ValueError, match="historical scoring"):
        trial.build(*exports)


def test_bad_file_preserves_prior_outputs(tmp_path, exports):
    paths = save(tmp_path, exports)
    target = tmp_path / "report"
    for ext in (".json", ".html"):
        target.with_suffix(ext).write_bytes(b"prior")
    with pytest.raises(ValueError):
        trial.publish(*paths[:3], paths[0].with_suffix(""))
    paths[1].write_text('{"a":1,"a":2}', encoding="utf8")
    with pytest.raises(ValueError):
        trial.publish(*paths[:3], target)
    for ext in (".json", ".html"):
        assert target.with_suffix(ext).read_bytes() == b"prior"
