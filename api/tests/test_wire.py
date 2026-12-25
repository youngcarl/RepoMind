"""Independent compact JSON oracle for escaped source text and schema limits."""

import json
from itertools import product

import pytest
from repomind import wire
from repomind.provider import Selection


def size(obj):
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))


@pytest.mark.parametrize("suffix", ["", "中文", "🤖", "\t\n\r", '"', "\\", "\x1f", "\0", "\u2028"])
def test_exact_length_each_source_is_counted_as_json(suffix):
    prompt = "task => " + suffix
    sizer = wire.Sizer(prompt)
    for count in range(7):
        sources = {f"a/{i}{suffix}.py": "x" + suffix * 90 for i in range(count)}
        low = {"task": prompt, "plan": ["x"], "sources": sources}
        high = dict(low, plan=["\x01" * 300] * 6)
        for payload in (low, high):
            plan = Selection.model_validate(dict(plan=payload["plan"], paths=["example"]))
            assert plan.plan == payload["plan"]
        b = sizer.measure(sources)
        assert b.source_json == size(sources)
        assert b.edit_min == size(low)
        assert b.edit_max == size(high)
        assert b.limit == 48000 and b.state == "fits"
        if not sources:
            assert b.repair_extra_max == 0
            continue
        longest = max(sources, key=size)
        previous = [{"path": longest, "after": "\0" * 850}] * 6
        repair = dict(high, diagnostic="\x02" * 950, previous_edits=previous)
        assert size(repair) - size(high) == b.repair_extra_max
        assert (
            wire.edit_payload(
                prompt,
                high["plan"],
                sources,
                diagnostic=repair["diagnostic"],
                edits=[{**e, "after": e["after"] + "z"} for e in previous],
            )
            == repair
        )


@pytest.mark.parametrize(
    ("length", "state"), [(37186, "fits"), (37187, "depends"), (48000, "depends"), (48001, "over")]
)
def test_minimum_and_maximum_equality_are_accepted(length, state):
    base = size({"task": "hi", "plan": ["x"], "sources": {"m": "文本"}})
    report = wire.Sizer("hi").measure({"m": "文本" + "z" * (length - base)})
    assert report.edit_min == length and report.edit_max == length + 10814
    assert report.state == state


def test_content_not_raw_length_and_no_cross_request_state():
    first = wire.Sizer("a")
    second = wire.Sizer("\n")
    for path, value in product(["\t.py", "a.py"], ["x" * 7, '"' * 7, "\x00" * 7]):
        content = {path: value}
        b = first.measure(content)
        assert b.source_json == size(content)
        assert b.edit_min + 1 == second.measure(content).edit_min
        assert set(b.model_dump()) == {
            "limit",
            "state",
            "source_json",
            "edit_min",
            "edit_max",
            "repair_extra_max",
        }


def test_longest_escaped_path_can_be_shorter_before_encoding():
    sources = {"a" * 22: "hello", '"' * 12: "ok"}
    budget = wire.Sizer("task").measure(sources)
    assert budget.repair_extra_max == 36473 + 24 * 6
