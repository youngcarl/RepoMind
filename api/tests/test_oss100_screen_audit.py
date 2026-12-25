from copy import deepcopy

import pytest

from scripts.oss100_report import screen_summary, verify_screen

CHOICE = dict(
    candidates=[
        dict(state="viable", risk=6, signals=["api_break"]),
        dict(state="viable", risk=2, signals=["branch_loss"]),
    ],
    selected=1,
    reason="risk",
)
EVENTS = [dict(status="complete")] * 3


def test_screen_archive():
    assert verify_screen([CHOICE], EVENTS, True) == [CHOICE]
    for wrong in [
        dict(selected=True),
        dict(selected=0),
        dict(reason="validity"),
        dict(metadata="extra"),
        dict(candidates=[]),
    ]:
        with pytest.raises(ValueError):
            verify_screen([CHOICE | wrong], EVENTS, True)
    for wrong in [
        dict(signals=["api_break"] * 2),
        dict(risk=5),
        dict(signals=["other"]),
        dict(state="other"),
        dict(extra=1),
    ]:
        d = deepcopy(CHOICE)
        d["candidates"][0].update(wrong)
        with pytest.raises(ValueError):
            verify_screen([d], EVENTS, True)


def test_no_double_count_and_single_recovery():
    with pytest.raises(ValueError):
        verify_screen([], EVENTS, True)
    assert (
        verify_screen([], EVENTS[:2] + [dict(status="truncated"), dict(status="complete")], True)
        == []
    )
    assert verify_screen([], EVENTS, False) == []
    rows = [dict(ok=True, screening=[CHOICE, CHOICE]), dict(ok=False, screening=[CHOICE])]
    stats = screen_summary(rows)
    assert (
        stats["decisions"] == 3
        and stats["tasks_with_alternative"] == 2
        and stats["delivered_with_alternative"] == 1
    )
