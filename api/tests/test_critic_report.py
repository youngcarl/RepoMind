"""Synthetic, nonexecuting review receipts. No real score or inference needed."""

import json
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

import pytest

from scripts import oss100_critic_report as critic


def probe(source):
    return dict(source=source, sha256=sha256(source.encode()).hexdigest())


@pytest.fixture
def review(monkeypatch):
    model = critic.report.base.MODEL
    pin = critic.report.PIN
    scores = [dict(label="first", manifest_sha256=pin, model=model, results=[])]
    calibration = dict(label="post_score_only", manifest=pin, model=model, results=[])
    doc = dict(label="separate_patch_review", model=model, manifest=pin, results=[])
    for i in range(100):
        key = f"demo__pkg-{i}"
        old = i < 20
        digest = sha256(f"review/{i}".encode()).hexdigest()
        # The .64 run can include the same topic with an unrelated successful patch.
        patch = sha256(f"fixed/{i}".encode()).hexdigest() if old else digest
        scores[0]["results"].append(dict(id=key, question="<fake>\nissue", ok=i != 20, patch=patch))
        calibration["results"].append(dict(id=key, old=dict(patch_sha256=digest) if old else None))
        if i == 20 or i > 30:
            continue
        doc["results"].append(
            dict(
                id=key,
                kind="old" if old else "control",
                patch_sha256=digest,
                usage=dict(input=20, output=10),
                probes=[probe(f"raise ValueError('</pre><script>{n}</script>')") for n in range(4)],
                baseline=["pass"] * 4,
                candidate=["pass"] * 4,
                reference=["pass"] * 4,
            )
        )
    monkeypatch.setattr(critic, "SCORE_PIN", critic.fingerprint(scores))
    monkeypatch.setattr(critic, "CALIBRATION_PIN", critic.fingerprint(calibration))
    return doc, scores, calibration


def test_separates_online_flags_from_hindsight_and_counts_controls(review):
    doc, scores, calibration = review
    rows = doc["results"]
    rows[0].update(
        baseline=["pass", "pass", "invalid", "error"],
        candidate=["assertion", "exception", "pass", "pass"],
        reference=["pass", "pass", "exception", "error"],
    )
    rows[1].update(baseline=["assertion"] * 4, candidate=["exception"] * 4)
    rows[2].update(candidate=["invalid", "error", "invalid", "error"])
    rows[3].update(candidate=["pass"] * 4, reference=["assertion"] * 4)
    rows[20].update(candidate=["pass", "pass", "pass", "assertion"])
    rows[21].update(
        candidate=["exception", "assertion", "error", "invalid"], reference=["assertion"] * 4
    )
    critic.validate(doc, scores, calibration)
    stats = critic.summarize(rows)
    assert stats["old"] == dict(
        n=20,
        measurable=18,
        blind=1,
        strict=1,
        forward=2,
        reverse=2,
        clean=1,
        mixed=1,
        blind_pairs=2,
        forward_pairs=6,
        reverse_pairs=5,
        unusable=7,
    )
    controls = stats["control"]
    assert (controls["blind"], controls["strict"], controls["clean"]) == (2, 1, 1)
    assert critic.signals(rows[0]) == dict(
        blind=[1, 2], strict=True, measurable=True, forward=[1, 2], reverse=[3], clean=False
    )
    assert critic.signals(rows[1])["blind"] == []
    rows[0]["reference"] = ["error"] * 4
    updated = critic.summarize(rows)["old"]
    for field in ("blind", "strict", "blind_pairs"):
        assert stats["old"][field] == updated[field]
    assert updated["forward"] == 1 and updated["mixed"] == 0


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("manifest",), "not pinned"),
        (("label",), "main_score"),
        (("model",), "other-model"),
        (("unknown",), "extra"),
        (("results",), []),
        (("results", 0, "kind"), "control"),
        (("results", 0, "id"), "demo__pkg-90"),
        (("results", 0, "patch_sha256"), "f" * 64),
        (("results", 0, "probes"), []),
        (("results", 0, "probes", 0, "sha256"), "0" * 64),
        (("results", 0, "probes", 0, "source"), None),
        (("results", 0, "probes", 0), probe(" ")),
        (("results", 0, "probes", 0), probe("x" * 4097)),
        (("results", 0, "probes", 0), probe("password='synthetic'")),
        (("results", 0, "candidate", 0), "timeout"),
        (("results", 0, "reference"), ["pass"] * 5),
        (("results", 0, "baseline"), None),
        (("results", 0, "usage", "input"), True),
        (("results", 0, "usage", "output"), -1),
        (("results", 0, "usage", "extra"), 0),
    ],
)
def test_bad_receipts_rejected(review, path, value):
    part = review[0]
    for key in path[:-1]:
        part = part[key]
    part[path[-1]] = value
    with pytest.raises(ValueError):
        critic.validate(*review)


def test_requires_exact_twenty_and_first_ten_controls(review):
    doc, scores, _ = review
    rows = doc["results"]
    rows.reverse()
    critic.validate(*review)
    rows[0].update(
        id=scores[0]["results"][31]["id"], patch_sha256=scores[0]["results"][31]["patch"]
    )
    with pytest.raises(ValueError, match="unbound"):
        critic.validate(*review)
    rows[0] = rows[1]
    with pytest.raises(ValueError, match="duplicate"):
        critic.validate(*review)


@pytest.mark.parametrize("index", [1, 2])
def test_published_files_are_bound_to_canonical_fingerprints(review, index):
    doc = review[index][0] if index == 1 else review[index]
    doc["results"].reverse()
    with pytest.raises(ValueError, match="anchors"):
        critic.validate(*review)


def test_atomic_static_output_escapes_code_and_keeps_prior_on_error(tmp_path, review):
    paths = [
        tmp_path / f"RepoMind-v1.1.{name}.json"
        for name in ("65-Critic", "64-Sol100", "64-Calibration")
    ]
    for path, data in zip(paths, review, strict=True):
        path.write_text(json.dumps(data), encoding="utf8")
    out = tmp_path / "review.html"
    stats = critic.publish(paths[0], out)
    assert stats["control"]["n"] == 10
    html = out.read_text(encoding="utf8")
    assert html.count('<details class="case">') == 30
    assert html.count("<pre>") == 120
    assert "&lt;script&gt;" in html and "<script>" not in html
    assert "&lt;fake&gt;" in html and "<fake>" not in html
    assert "十项主协议" in html and "误报" in html and "正反并存" in html
    paths[0].write_text('{"model":1,"model":1}', encoding="utf8")
    with pytest.raises(ValueError, match="duplicate"):
        critic.publish(paths[0], out)
    assert out.read_text(encoding="utf8") == html


def test_cli_loads_without_external_packages():
    run = subprocess.run(
        [sys.executable, "-I", "-S", "-B", str(Path(critic.__file__)), "--help"],
        text=True,
        capture_output=True,
        check=True,
        timeout=20,
    )
    assert "--out" in run.stdout
