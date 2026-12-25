import pytest

from scripts.oss100_supplement import disrupted


@pytest.mark.parametrize(
    "fields,allowed",
    [
        ({}, True),
        (dict(profile="semantic-v5"), False),
        (dict(ok=True), False),
        (dict(http=429), False),
        (dict(candidate_checks=[dict(state="passed")]), False),
        (dict(budget=[dict(status="complete")]), False),
        (dict(diagnosis="test_failed"), False),
        (dict(diagnosis="worker_error", candidate_checks=[dict(state="unavailable")]), True),
        (dict(diagnosis="test_failed", candidate_checks=[dict(state="independent")]), False),
    ],
)
def test_only_uncertain_tasks(fields, allowed):
    row = dict(
        ok=False,
        profile="screen-v6",
        diagnosis="provider_timeout",
        budget=[dict(status="unconfirmed")],
    )
    assert disrupted(row | fields) is allowed


@pytest.mark.parametrize(
    "change,expected",
    [
        ({}, True),
        ({"task": "existing"}, False),
        ({"ok": True}, False),
        ({"patch": "saved"}, False),
        ({"candidate_checks": [{"state": "independent"}]}, False),
        ({"failure": "test_failed"}, False),
        ({"budget": [{"stage": "plan", "status": "complete"}]}, False),
        ({"profile": "judge-v10"}, False),
    ],
)
def test_only_unsubmitted_read_failure(change, expected):
    r = dict(
        ok=False,
        profile="policy-v11",
        stage="retrieval",
        failure="ReadError",
        budget=[{"stage": "locate", "status": "complete"}],
    )
    assert disrupted(r | change) is expected
