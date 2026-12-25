"""A failed task and an unavailable measurement have different denominators."""

import pytest
from repomind.benchmark_score import score

IDS = ("slug", "duration", "wrap", "month", "decimal", "mapping")
UNKNOWN = dict(first_round_rate=None, behavior_rate=None, delivery_rate=None)


def row(item, calls=2, **fields):
    data = dict(
        id=item,
        mode="openai",
        stage="verified",
        ok=True,
        behavior_passed=True,
        stages=["planning", "edit", "repair"][:calls],
        usage={"calls": calls, "reported_calls": calls},
    )
    return {**data, **fields}


def test_full_batch_counts_task_outcomes_not_requests():
    rows = [row(name) for name in IDS[:3]]
    rows.append(row("month", calls=3))
    rows.append(
        row(
            "mapping",
            calls=1,
            stage="failed",
            ok=False,
            behavior_passed=False,
            failure="not_reviewable",
            diagnosis="provider_protocol",
        )
    )
    rows.append(
        row("decimal", stage="verification", ok=False, behavior_passed=False, failure="upstream")
    )
    assert score(rows, IDS, remote=True) == dict.fromkeys(UNKNOWN, 4 / 6)
    assert score(rows, IDS, remote=True, retry=True) == {
        **dict.fromkeys(UNKNOWN, 4 / 6),
        "first_round_rate": None,
    }


@pytest.mark.parametrize(
    "failure", ["independent", "upstream", "scope", "static", "git_apply", "gate"]
)
def test_failed_valid_retry_is_a_measured_zero(failure):
    data = row("wrap", stage="verification", ok=False, behavior_passed=False, failure=failure)
    assert score([data], IDS, remote=True, retry=True) == dict(
        first_round_rate=None, behavior_rate=0, delivery_rate=0
    )


@pytest.mark.parametrize("stage", ["independent_approval", "handoff"])
def test_post_test_outage_does_not_erase_behavior(stage):
    rows = [row(item) for item in IDS]
    rows[0].update(ok=False, stage=stage, failure="HTTPStatusError:500")
    assert score(rows, IDS, remote=True) == {**UNKNOWN, "behavior_rate": 1.0}


@pytest.mark.parametrize(
    "override",
    [
        dict(http=401),
        dict(mode="reference"),
        dict(usage={}),
        dict(usage={"calls": 2, "reported_calls": 1}),
        dict(usage={"calls": True, "reported_calls": True}),
        dict(stages=["planning", "repair"]),
        dict(stage="submission", ok=False, behavior_passed=False),
        dict(stage="verification", ok=False, behavior_passed=False, failure="container_start"),
        dict(
            stage="failed",
            ok=False,
            behavior_passed=False,
            failure="not_reviewable",
            diagnosis="provider_timeout",
        ),
    ],
)
def test_bad_rows_are_not_dropped_or_scored_as_failures(override):
    rows = [row(item) for item in IDS]
    rows[-1].update(override)
    assert score(rows, IDS, remote=True) == UNKNOWN


def test_reference_missing_and_repeated_rows_do_not_create_a_first_round():
    rows = [row(item) for item in IDS]
    assert score(rows, IDS, remote=False) == UNKNOWN
    assert score(rows[:-1], IDS, remote=True) == UNKNOWN
    assert score(rows[:-1] + rows[:1], IDS, remote=True) == UNKNOWN
    assert score(rows[:-1] + [row("unknown")], IDS, remote=True) == UNKNOWN
    assert score([], IDS, remote=True, retry=True) == UNKNOWN
    assert score(rows[:1] * 2, IDS, remote=True, retry=True) == UNKNOWN
    assert score(rows[:1], IDS, remote=True, retry=True) == {
        **UNKNOWN,
        "behavior_rate": 1,
        "delivery_rate": 1,
    }
