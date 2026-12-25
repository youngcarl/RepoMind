import pytest

from api.tests.test_critic_report import review as review
from scripts import oss100_critic_report_v12 as report


def test_stability_reduces_false_flags_without_using_reference(review):
    doc, scores, calibration = review
    rows = doc["results"]
    for row in rows:
        row["repeat"] = row["baseline"].copy()
    rows[0]["candidate"] = ["assertion", "pass", "pass", "exception"]
    rows[1]["candidate"] = ["assertion", "pass", "exception", "pass"]
    rows[-1]["candidate"] = rows[0]["candidate"].copy()
    rows[-1]["repeat"][0] = "exception"
    cases = report.validate(doc, scores, calibration)
    assert "<script>" not in report.render(doc, cases)
    assert report.summary(rows)["old"]["strong"] == 1
    assert report.summary(rows)["control"]["strong"] == 0
    assert report.summary(rows)["control"]["stable"] == 1
    assert report.summary(rows)["old"]["original"] == 2
    rows[0]["reference"] = ["assertion"] * 4
    assert report.summary(rows)["old"]["strong"] == 1


@pytest.mark.parametrize("repeat", [[], None, ["pass"] * 3, ["err"] * 4])
def test_no_malformed_second_baseline(review, repeat):
    doc, scores, calibration = review
    for row in doc["results"]:
        row["repeat"] = row["baseline"]
    doc["results"][-1]["repeat"] = repeat
    with pytest.raises(ValueError, match="repeat states"):
        report.validate(doc, scores, calibration)
