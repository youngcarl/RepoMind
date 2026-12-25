"""Controls remain stable even if a patch changes line numbers."""

import pytest
from repomind.large_repo import mask_comments

from scripts.oss_sandbox import matches_checkout, validate_result


def test_recheck_original_comments_after_line_shift():
    original = "x = 3\n# some_token='example-value'\nreturn_value = 1\n"
    visible = mask_comments(original)
    assert visible and visible != original
    changes = "x = 4\n"
    assert matches_checkout(original, visible, changes + visible, changes + original)
    assert not matches_checkout(original, visible, changes + visible, changes + visible)
    assert not matches_checkout(original, visible, visible + visible, original + original)
    assert not matches_checkout(original, visible, changes + visible, original)
    assert not matches_checkout(original, visible, "x = 3\n", "x = 3\n")


@pytest.mark.parametrize(
    "fake", ["120 passed in 0.6s", "20 passed, 1 skipped in 0.10s", "20 passed in 0.50s\nfailed"]
)
def test_do_not_overcount_aggregate(fake):
    with pytest.raises(RuntimeError, match="upstream"):
        validate_result("decimal", [[0, "PASS pytest/13530"], [0, fake]], False)


@pytest.mark.parametrize("fake", ["BYPASS", "PASS\nanother error", "PASS: 62", ""])
def test_full_last_line_only(fake):
    with pytest.raises(RuntimeError, match="independent"):
        validate_result("wrap", [[0, fake], [0, "PASS: 62"]], False)


def test_reject_exception_name_out_of_context():
    with pytest.raises(RuntimeError, match="negative_control"):
        validate_result("month", [[1, "AssertionError: expected IndexError"]], True)
    validate_result("month", [[1, "IndexError: old checkout"]], True)
