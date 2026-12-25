"""Contract for event times recorded by store, flow, lifecycle and review endpoints."""

from datetime import datetime, timedelta, timezone
from fractions import Fraction
from math import ceil
from random import Random

import pytest
from repomind.store import utc
from repomind.timing import distribution, timings

_ORIGIN = datetime(2026, 2, 28, 23, 59, 59, 995000, tzinfo=timezone.utc)


def stamp(ms):
    return (_ORIGIN + timedelta(milliseconds=ms)).isoformat(timespec="microseconds")


def trace(*pairs):
    return [(i, name, stamp(ms)) for i, (name, ms) in enumerate(pairs, 1)]


def expected(**updates):
    return {"queue": [], "execution": [], "model": [], "verification": [], "review": [], **updates}


@pytest.mark.parametrize("decision", ["approved", "rejected"])
def test_actual_event_shape_with_repair_and_wait_for_human(decision):
    events = trace(
        ("queued", 0),
        ("started", 12),
        ("retrieval", 16),
        ("model", 17),
        ("usage", 38),
        ("plan", 39),
        ("model", 45),
        ("usage", 73),
        ("proposal", 75),
        ("verification", 78),
        ("repair", 82),
        ("model", 83),
        ("usage", 117),
        ("proposal", 120),
        ("impact", 125),
        ("verification", 129),
        ("ready", 133),
        (decision, 86_400_133),
    )
    original = events.copy()
    assert timings(events) == expected(
        queue=[12], execution=[121], model=[21, 28, 34], verification=[3, 9], review=[86_400_000]
    )
    assert events == original


def test_seed_never_gets_imputed_start_or_terminal_durations():
    events = trace(
        ("queued", 0),
        ("retrieval", 7),
        ("plan", 10),
        ("proposal", 14),
        ("impact", 15),
        ("verification", 22),
        ("ready", 23),
        ("approved", 73),
    )
    assert timings(events) == expected(verification=[8], review=[50])


def test_failed_after_abandoned_model_request():
    events = trace(
        ("queued", 0),
        ("started", 1),
        ("model", 5),
        ("usage", 17),
        ("plan", 21),
        ("model", 22),
        ("failed", 70),
        ("usage", 82),
        ("ready", 90),
        ("approved", 100),
    )
    assert timings(events) == expected(queue=[1], execution=[69], model=[12])


def test_cancellation_retains_only_completed_samples():
    events = trace(
        ("queued", 0),
        ("started", 2),
        ("model", 5),
        ("usage", 13),
        ("proposal", 14),
        ("cancelled", 15),
        ("verification", 17),
        ("ready", 20),
        ("approved", 30),
    )
    assert timings(events) == expected(queue=[2], model=[8])
    assert timings(trace(("queued", 1), ("cancelled", 5))) == expected()


def test_reclaimed_job_reports_queue_once_without_cross_lease_pairing():
    events = trace(
        ("queued", 1),
        ("started", 3),
        ("model", 4),
        ("usage", 10),
        ("proposal", 14),
        ("started", 60),
        ("impact", 62),
        ("verification", 65),
        ("model", 68),
        ("started", 100),
        ("usage", 102),
        ("model", 105),
        ("usage", 120),
        ("ready", 140),
        ("rejected", 155),
    )
    assert timings(events) == expected(queue=[2], model=[6, 15], review=[15])


@pytest.mark.parametrize(
    ("events", "wanted"),
    [
        ([], expected()),
        ([("queued", 2), ("failed", 10)], expected()),
        ([("started", 4), ("failed", 7)], expected(execution=[3])),
        ([("queued", 3), ("queued", 4), ("started", 6), ("ready", 8)], expected(execution=[2])),
        ([("queued", 1), ("started", 2), ("queued", 4), ("ready", 10)], expected(queue=[1])),
        (
            [("started", 1), ("ready", 4), ("approved", 8), ("rejected", 11)],
            expected(execution=[3], review=[4]),
        ),
        ([("usage", 1), ("model", 2)], expected()),
        ([("model", 1), ("plan", 5), ("usage", 7)], expected()),
        ([("model", 1), ("model", 4), ("usage", 6), ("usage", 9)], expected(model=[2])),
        (
            [("proposal", 2), ("impact", 4), ("verification", 8), ("verification", 13)],
            expected(verification=[6]),
        ),
        ([("proposal", 3), ("repair", 9), ("verification", 18)], expected()),
        ([("proposal", 3), ("proposal", 5), ("verification", 8)], expected(verification=[3])),
        ([("verification", 2), ("impact", 4), ("ready", 9)], expected()),
        ([("ready", 1), ("cancelled", 2), ("approved", 3)], expected()),
        ([("queued", 0), ("started", 5), ("ready", 20)], expected(queue=[5], execution=[15])),
    ],
)
def test_missing_duplicate_and_unrelated_events(events, wanted):
    assert timings(trace(*events)) == wanted


def test_valid_zeroes_microseconds_and_timezone_syntax():
    t = utc()
    assert timings(
        [(1, "queued", t), (2, "started", t), (3, "ready", t), (4, "approved", t)]
    ) == expected(queue=[0], execution=[0], review=[0])
    assert timings(
        [
            (2, "queued", "2026-01-01T07:15:00Z"),
            (9, "started", "2026-01-01T07:15:00.000999+00:00"),
            (13, "model", "2026-01-01T07:15:00.001001Z"),
            (14, "usage", "2026-01-01T07:15:00.002001+00:00"),
            (20, "failed", "2026-01-01T07:15:00.004998+0000"),
        ]
    ) == expected(queue=[0], execution=[3], model=[1])


def test_backwards_clock_is_not_clamped_to_zero_and_new_spans_can_start():
    events = trace(
        ("queued", 0),
        ("started", 3),
        ("model", 10),
        ("usage", 7),
        ("proposal", 20),
        ("verification", 24),
        ("ready", 28),
        ("approved", 32),
    )
    assert timings(events) == expected(queue=[3], verification=[4], review=[4])
    assert (
        timings(
            [
                (1, "model", "2026-01-01T00:00:00.000002Z"),
                (2, "usage", "2026-01-01T00:00:00.000001Z"),
            ]
        )
        == expected()
    )


@pytest.mark.parametrize(
    "malformed",
    [
        "",
        "not-a-date",
        "2026-02-30T01:02:03Z",
        "2026-01-01T00:00:00",
        "2026-01-01",
        "2026-01-01T00:00:00+08:00",
        "2026-01-01T00:00:00.1234567Z",
        False,
        123,
        None,
        [],
    ],
)
def test_bad_timestamp_drops_open_spans_but_not_valid_neighbors(malformed):
    events = [
        (1, "queued", stamp(0)),
        (2, "started", stamp(2)),
        (3, "model", malformed),
        (4, "usage", stamp(10)),
        (5, "model", stamp(12)),
        (6, "usage", stamp(18)),
        (7, "ready", stamp(30)),
        (8, "approved", stamp(40)),
    ]
    assert timings(events) == expected(queue=[2], model=[6], review=[10])


@pytest.mark.parametrize(
    "bad_record",
    [
        None,
        "abc",
        {},
        (2, "failed"),
        (None, "ready", stamp(4)),
        (-1, "ready", stamp(4)),
        (True, "ready", stamp(4)),
        (3.0, "ready", stamp(4)),
        (3, None, stamp(4)),
        (3, "", stamp(4)),
        (2, "ready", stamp(5)),
        (1, "ready", stamp(5)),
    ],
)
def test_sequence_corruption_invalidates_whole_task_instead_of_reordering(bad_record):
    events = trace(("queued", 0), ("started", 2))
    assert timings([*events, bad_record]) == expected()


def test_samples_do_not_share_lists_or_mutate_another_result():
    first = timings([])
    first["queue"].append(0)
    assert first == expected(queue=[0])
    assert timings(None) == expected()
    assert timings("") == expected()


@pytest.mark.parametrize(
    ("values", "count", "p50", "p95"),
    [
        ([], 0, None, None),
        (None, 0, None, None),
        (b"123", 0, None, None),
        ({"x": 4}, 0, None, None),
        ([False, True, -2, "12", float("inf"), None, 3.0, []], 0, None, None),
        ([5], 1, 5, 5),
        ([9, 2], 2, 2, 9),
        ([2, 3, 6, 8, 10], 5, 6, 10),
        ([0, 0, True, 1, -1, 5.5], 3, 0, 1),
        (list(range(1, 21)), 20, 10, 19),
        (list(range(21, 0, -1)), 21, 11, 20),
        ([10**25, 0, 1], 3, 1, 10**25),
    ],
)
def test_distributions_keep_real_zeroes_and_reject_non_integer_samples(values, count, p50, p95):
    assert distribution(values) == {"count": count, "p50_ms": p50, "p95_ms": p95}


def test_nearest_rank_oracle_handles_repeated_values_and_does_not_sort_in_place():
    rng = Random(121)
    for n in range(1, 107):
        samples = [rng.randrange(32) for _ in range(n)]
        original = samples.copy()
        ranked = sorted(samples)
        assert distribution(samples) == {
            "count": n,
            "p50_ms": ranked[ceil(Fraction(n, 2)) - 1],
            "p95_ms": ranked[ceil(Fraction(n * 19, 20)) - 1],
        }
        assert original == samples
