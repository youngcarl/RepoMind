"""The v12 ten-probe report verifies the fourth ledger without counting its probes."""

from copy import deepcopy

import pytest

from api.tests import test_calibration_report_v11 as fixtures
from api.tests.test_oss100_compare_v12 import batch66
from scripts import oss100_calibration_report_v12 as audit


@pytest.fixture
def inputs(monkeypatch):
    _, pre, old, _ = fixtures.exports.__wrapped__(monkeypatch)
    monkeypatch.setattr(audit, "OLD_PIN", audit.pin(old))
    batch = batch66()
    pre["profile"] = batch["profile"]
    post = deepcopy(old)
    post.update(profile=batch["profile"], proof=batch["report_sha256"])
    rows = post["results"]
    rows[0]["old"]["states"][5] = "pass"
    rows[4]["old"]["states"][6] = "assertion"
    rows[5]["old"]["states"][8] = "exception"
    post["summary"] = fixtures.source.summarize(rows, policy=True)
    return old, pre, post, [batch]


def test_v12_publish_preserves_all_ten_old_cells_and_no_critic_sources(inputs, tmp_path):
    paths = fixtures.save(tmp_path, inputs)
    scores = tmp_path / "RepoMind-v1.1.66-Sol100.json"
    paths[3].rename(scores)
    out = tmp_path / "RepoMind-v1.1.66-Trust"
    data = audit.publish(*paths[:3], out)
    assert data == audit.paired.prior.read(tmp_path / "RepoMind-v1.1.66-Trust.json")
    assert data["version"] == "1.1.66" and data["profile"] == "critic-v12"
    assert data["scope"] == "pre_edit_ten_only"
    assert list(data["trials"]) == ["old", "pre", "post"]
    for phase, n in [("old", 100), ("pre", 20), ("post", 100)]:
        trial = data["trials"][phase]
        assert len(trial["channels"]) == 10
        assert sum(b["total"] for b in trial["bands"].values()) == n * 10
        assert trial["matched"]["old_patches"] == 20
        assert trial["marginal"]["10"]["detected"] == trial["matched"]["detected"]
    changes = data["transitions"]
    assert {k: len(v) for k, v in changes.items()} == dict(retained=2, gained=2, lost=1, neither=15)
    assert changes["lost"] == [data["results"][0]["id"]]
    assert changes["gained"] == [data["results"][i]["id"] for i in (4, 5)]
    assert data["trials"]["pre"]["matched"]["detected"] == 0
    html = (tmp_path / "RepoMind-v1.1.66-Trust.html").read_text("utf8")
    assert html.count('class="case"') == 100 and html.count('data-old="1"') == 20
    assert ".66 预校准" in html and ".65 正式" in html and "1.1.66" in html
    assert "旧版未设置" not in html and "1.1.65</title>" not in html
    assert "Patch Critic" in html and "不计入此处" in html and "命中 ≠ 选对" in html
    assert "from demo import" not in html and "from demo import" not in repr(data)


@pytest.mark.parametrize(
    "alter",
    [
        lambda a, b, c, d: a.update(proof="d" * 64),
        lambda a, b, c, d: b.update(profile="policy-v11"),
        lambda a, b, c, d: c.update(profile="policy-v11"),
        lambda a, b, c, d: c.update(proof=a["proof"]),
        lambda a, b, c, d: c["results"][2]["old"].update(rounds=[1]),
        lambda a, b, c, d: c["results"][1]["old"]["states"].extend(["pass"] * 4),
        lambda a, b, c, d: c["results"][5]["scores"].__setitem__(7, 0),
        lambda a, b, c, d: d[0].update(profile="policy-v11"),
        lambda a, b, c, d: d[0]["results"][1].pop("critic_budget"),
        lambda a, b, c, d: d[0]["results"][0]["critic_budget"][0].update(limit=123),
        lambda a, b, c, d: d[0]["results"][1]["critic"]["rounds"][0].update(reason="quiet"),
        lambda a, b, c, d: d[0]["results"][0]["critic"]["probes"][0].update(source="altered"),
        lambda a, b, c, d: d[0]["critic"]["combined_usage"].update(calls=0),
    ],
)
def test_invalid_or_cross_profile_inputs_are_not_publishable(inputs, alter):
    alter(*inputs)
    with pytest.raises(ValueError):
        audit.build(*inputs)


def test_unexpected_critic_output_cannot_be_backfilled_into_a_pre_registration(inputs):
    _, pre, _, scores = inputs
    pre["sealed"][0]["critic"] = scores[0]["results"][0]["critic"]
    pre["proof"] = audit.pin(pre["sealed"])
    with pytest.raises(ValueError, match="unsealed source"):
        audit.build(*inputs)


def test_formal_critic_score_file_is_required_even_if_policy_file_exists(inputs, tmp_path):
    paths = fixtures.save(tmp_path, inputs)
    with pytest.raises(ValueError):
        audit.publish(*paths[:3], tmp_path / "trust")
    assert not (tmp_path / "trust.html").exists()
