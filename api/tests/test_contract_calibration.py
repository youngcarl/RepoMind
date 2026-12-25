import pytest

from scripts.oss100_contract_calibration import scripts, sha, summarize


@pytest.mark.parametrize(
    ("old", "ref", "detected", "extra", "strict"),
    [
        (["pass"] * 5, ["pass"] * 5, 0, 0, 0),
        (["assertion"] * 5, ["assertion"] * 5, 0, 0, 0),
        (["assertion"] * 5, ["pass"] * 5, 1, 0, 1),
        (["pass"] * 3 + ["error", "exception"], ["pass"] * 5, 1, 1, 0),
        (["pass"] * 3 + ["assertion", "invalid"], ["pass"] * 5, 1, 1, 1),
        (["pass"] * 3 + ["error", "invalid"], ["pass"] * 5, 0, 0, 0),
        (["pass"] * 3 + ["assertion", "invalid"], ["pass"] * 3 + ["invalid", "error"], 0, 0, 0),
    ],
)
def test_failure_only_counts_when_same_probe_passes_reference(old, ref, detected, extra, strict):
    results = summarize(
        [dict(old=dict(rounds=[2], states=old), reference=ref), dict(old=None, reference=ref)]
    )
    assert results["old_patches"] == results["old_rounds"] == 1
    assert results["detected"] == detected
    assert results["detection_by_assertion"] == strict
    assert results["extra_only"] == extra
    assert results["references"] == 2


def test_missing_and_filtered_sources_are_not_restored():
    script = "import a\nassert a.f(1)==0"
    item = dict(source=script, sha256=sha(script.encode()))
    row = dict(
        execution=dict(probes=[item] * 3),
        contract=dict(probes=[item, dict(source=None, sha256="a" * 64)]),
    )
    assert scripts(row) == (script, script, script, "", "")
    item["source"] += "evil"
    with pytest.raises(ValueError, match="probe digest"):
        scripts(row)


def test_replay_targets_actual_single_file_not_reference():
    from scripts.oss100_contract_calibration import historical_path

    patch = b"--- a/alt.py\n+++ b/alt.py\n@@ -1 +1 @@\n-flag = 0\n+flag = 1\n"
    assert historical_path(patch, {"test_x.py": ""}) == "alt.py"
    with pytest.raises(ValueError):
        historical_path(patch, {"alt.py": ""})
    with pytest.raises(ValueError):
        historical_path(patch + patch.replace(b"alt.py", b"other.py"), {})
