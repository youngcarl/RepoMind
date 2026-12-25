"""Repair-only context must stay within the original disclosure and input budget."""

from repomind import repair_context, wire


def build(before, after, source, diagnostic="failed"):
    edits = [{"path": "m.py", "before": before, "after": after}]
    original = wire.edit_payload(
        "q", ["plan"], {"m.py": source}, diagnostic=diagnostic, edits=edits
    )
    return original, repair_context.enrich(original, edits)


def test_display_location_and_replacement_tail():
    initial, repair = build("ab\nxy\n", "abc" + "t" * 900 + "end", "prefix\n    ab\nxy\n")
    assert "L2-3, col 5, 6 chars" in repair["diagnostic"]
    assert repair["previous_edits"][0]["after"].startswith("abc")
    assert repair["previous_edits"][0]["after"].endswith("end")
    assert initial["previous_edits"][0]["after"].endswith("t")
    assert len(repair["previous_edits"][0]["after"]) <= wire.AFTER_LENGTH


def test_ambiguous_or_missing_anchors_dont_expose_originals():
    for before in ["aa", "not_in_sources"]:
        original, repair = build(before, "b", "aaa")
        assert "no unique match" in repair["diagnostic"]
        assert "not_in_sources" not in wire.encode(repair)
        assert original["sources"] == repair["sources"]


def test_escape_expansion_enforces_wire_limit_and_keeps_whole_source():
    original, repair = build("x", chr(0) * 900 + "end", "x" + "s" * 46900)
    assert len(wire.encode(original)) > wire.LIMIT
    assert len(wire.encode(repair)) <= wire.LIMIT
    assert repair["previous_edits"][0]["after"].endswith("end")
    assert all(repair[k] == original[k] for k in ("sources", "task", "plan"))
    orig, failed = build("x", "y", "x" * wire.LIMIT)
    assert failed == orig and len(wire.encode(failed)) > wire.LIMIT


def test_full_diagnostic_and_empty_history_stay_intact():
    original, repair = build("x", "y", "x", "a" * wire.DIAGNOSTIC_LENGTH)
    assert repair == original
    assert repair_context.enrich({}, []) == {}


def test_repeated_matches_are_not_silently_picked():
    _, repair = build("same", "new", "same\nfoo\nsame\nother\nsame\nsame")
    assert "visible matches at L1, L3, L5;" in repair["diagnostic"]
    assert "L6" not in repair["diagnostic"]
    assert "foo" not in repair["diagnostic"]


def test_refinement_distinct_from_legacy_and_first():
    from dataclasses import replace

    import pytest
    from repomind.config import Config

    from scripts import oss100_run as runner

    c = Config(
        provider="openai",
        demo=False,
        base_url=runner.core.URL,
        model=runner.MODEL,
        key="fixture",
        oss_benchmark=True,
        sol_grounded=True,
    )
    revised = replace(c, sol_refine=True)
    assert revised.guided_repair and not c.guided_repair
    assert revised.route_id not in (c.route_id, replace(c, sol_legacy=True).route_id)
    assert replace(c, oss_benchmark=False, sol_grounded=False).guided_repair
    with pytest.raises(ValueError):
        replace(revised, sol_legacy=True)
    with pytest.raises(ValueError):
        replace(revised, sol_grounded=False)
