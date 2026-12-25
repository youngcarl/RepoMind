"""Synthetic offline calibration. Never open a user repository, real suite, or grading file."""

import json
from copy import deepcopy

import pytest

from api.tests import test_calibration_report as legacy
from api.tests.test_oss100_compare_v11 import new_batch
from scripts import oss100_calibration_report_v11 as audit
from scripts import oss100_judge_calibration as source


def extend(suite):
    if not suite["execution"]:
        return dict(baseline=["invalid"] * 10, reference=["invalid"] * 10, scores=[0] * 10)
    return dict(
        scores=suite["policy"]["weights"][:],
        baseline=sum((suite[k]["baseline"] for k in audit.PARTS), []),
        reference=["pass"] * 10,
    )


@pytest.fixture
def exports(monkeypatch):
    _, _, old, _ = legacy.exports.__wrapped__(monkeypatch)
    monkeypatch.setattr(audit, "OLD_PIN", audit.pin(old))
    batch = new_batch()
    rows = deepcopy(old["results"])
    sealed = []
    for r, s in zip(rows, batch["results"], strict=True):
        r.update(extend(s))
        if r["old"] is None:
            continue
        r["old"]["states"] = ["pass"] * 10
        suite = {k: deepcopy(s[k]) for k in ("id", "sha256", "challenge", *audit.PARTS)}
        suite["usage"] = s["budget"][:2]
        for key in (*audit.PARTS, "challenge"):
            suite[key]["rounds"] = []
        suite["contract"]["strategy"] = None
        suite["challenge"].update(category=None, strategy=None)
        sealed.append(suite)
    metadata = dict(
        profile=batch["profile"], model=batch["model"], manifest=batch["manifest_sha256"]
    )

    def doc(label, proof, replay):
        return dict(
            metadata,
            label=label,
            proof=proof,
            results=replay,
            summary=source.summarize(replay, policy=True),
        )

    pre = doc("pre_registered", audit.pin(sealed), deepcopy(rows[:20]))
    pre["sealed"] = sealed
    rows[0]["old"]["states"][5] = "assertion"  # speculative channel, abstain
    rows[1]["old"]["states"][7:] = ["assertion", "pass", "exception"]  # corroborated
    rows[2]["reference"][7:] = ["exception", "pass", "assertion"]
    rows[3]["old"]["states"][0] = "assertion"
    rows[3]["reference"][9] = "assertion"  # both directions, excluded from net
    rows[4]["reference"][7] = "invalid"
    rows[5]["old"]["states"][7] = "error"
    post = doc("post_score_only", batch["report_sha256"], rows)
    return old, pre, post, [batch]


def save(folder, exports):
    paths = [
        folder / name
        for name in ("old.json", "pre.json", "post.json", "RepoMind-v1.1.65-Sol100.json")
    ]
    for path, data in zip(paths, exports, strict=True):
        path.write_text(json.dumps(data), encoding="utf8")
    return paths


def test_offline_publication(tmp_path, exports):
    paths = save(tmp_path, exports)
    original = [p.read_bytes() for p in paths]
    data = audit.publish(*paths[:3], tmp_path / "trust")
    assert original == [p.read_bytes() for p in paths]
    assert data == json.loads((tmp_path / "trust.json").read_bytes())
    html = (tmp_path / "trust.html").read_text("utf8")
    assert html.count('class="case"') == 100 and html.count('data-old="1"') == 20
    assert "命中 ≠ 选对" in html and "不是盲测" in html and "弃权" in html and "不能回填" in html
    assert "sealed" not in json.dumps(data) and "from demo import" not in html
    assert data["controls"] == [3, 5, 7] and data["hypotheses"] == [6, 9]
    t = data["trials"]
    assert [t[k]["summary"]["references"] for k in audit.RUNS] == [100, 20, 100]
    assert t["pre"]["matched"]["detected"] == 0
    post = t["post"]
    m = post["matched"]
    assert m["detected"] == 3 and m["reverse_patches"] == 2 and m["net_clean"] == 2
    assert (m["preferred_reference"], m["preferred_wrong"], m["abstained"]) == (1, 1, 18)
    assert post["marginal"]["delta"] == dict(
        detected=1, trusted_detected=1, reverse_patches=2, trusted_reverse=2, net_clean=0
    )
    assert sum(x["total"] for x in post["bands"].values()) == 1000
    assert sum(x["trusted"] for x in post["channels"].values()) == post["summary"]["trusted"]
    assert post["channels"]["范围边界"]["trusted_unknown"] == 1
    cases = [r["trials"]["post"] for r in data["results"]]
    assert cases[0]["hits"] == [6] and cases[0]["preference"] == "tie"
    assert cases[1]["trusted_hits"] == [8, 10] and cases[1]["preference"] == "reference"
    assert cases[2]["trusted_reverse"] == [8, 10] and cases[2]["preference"] == "wrong"
    assert cases[3]["net_clean"] is False
    assert cases[4]["reverse"] == cases[5]["hits"] == []
    assert cases[20]["net_clean"] is cases[20]["preference"] is None
    assert list(data["results"][20]["trials"]) == ["old", "post"]


@pytest.mark.parametrize(
    "alter",
    [
        lambda old, pre, post, s: old.update(proof="a" * 64),
        lambda old, pre, post, s: pre.update(label="post_score_only"),
        lambda old, pre, post, s: pre["sealed"][1]["usage"][0].update(limit=1),
        lambda old, pre, post, s: pre["results"].pop(),
        lambda old, pre, post, s: pre["results"][0].update(id="unpaired"),
        lambda old, pre, post, s: post.update(model="other"),
        lambda old, pre, post, s: post.update(profile="judge-v10"),
        lambda old, pre, post, s: post.update(proof="b" * 64),
        lambda old, pre, post, s: post["summary"].update(abstained=False),
        lambda old, pre, post, s: post["results"][0]["scores"].__setitem__(8, True),
        lambda old, pre, post, s: post["results"][0]["baseline"].__setitem__(0, "exception"),
        lambda old, pre, post, s: post["results"][0]["reference"].pop(),
        lambda old, pre, post, s: post["results"][0]["old"]["states"].__setitem__(9, "ignored"),
        lambda old, pre, post, s: post["results"][0]["old"].update(rounds=[1]),
        lambda old, pre, post, s: post["results"][0]["old"].update(patch_sha256="d" * 64),
        lambda old, pre, post, s: post["results"][99].update(control_sha="a" * 64),
        lambda old, pre, post, s: s[0].update(profile="judge-v10"),
        lambda old, pre, post, s: s[0]["results"][1]["policy"]["weights"].__setitem__(9, 10),
        lambda old, pre, post, s: s.append(s[0]),
    ],
)
def test_rejects_modified_receipts(exports, alter):
    alter(*exports)
    with pytest.raises(ValueError):
        audit.build(*exports)


def test_pre_checks_are_recomputed_even_with_an_updated_seal(exports):
    _, pre, _, _ = exports
    suite = pre["sealed"][0]
    suite["policy"]["weights"][9] = pre["results"][0]["scores"][9] = 64
    pre["proof"] = audit.pin(pre["sealed"])
    pre["summary"] = source.summarize(pre["results"], policy=True)
    with pytest.raises(ValueError, match="policy weights"):
        audit.build(*exports)


def test_swapping_candidates_requires_swapping_the_decision(monkeypatch):
    r = dict(
        reference=["pass"] * 10,
        old={"states": ["assertion"] * 10},
        scores=[90] * 10,
        baseline=["pass"] * 10,
    )
    monkeypatch.setattr(audit.policy_rank, "decide", lambda *args: (1, "first"))
    with pytest.raises(ValueError, match="order-dependent"):
        audit.preference(r)


def test_bad_input_and_output_collisions_cannot_replace_existing_files(tmp_path, exports):
    paths = save(tmp_path, exports)
    out = tmp_path / "result"
    existing = out.with_suffix(".html")
    existing.write_bytes(b"previous")
    with pytest.raises(ValueError):
        audit.publish(*paths[:3], tmp_path / "old")
    paths[3].write_bytes(b"[]")
    with pytest.raises(ValueError):
        audit.publish(*paths[:3], out)
    assert existing.read_bytes() == b"previous" and not out.with_suffix(".json").exists()
