"""Offline disclosure, identity binding and exact planner wire-budget regression tests."""

import json
import re
from copy import deepcopy

import pytest
from repomind import context_scope, impact, indexer, provider
from repomind.context_scope import planning_payload, prepare
from repomind.sample import SAMPLE_FILES, SAMPLE_PROMPT
from repomind.snapshots import digest


def inputs(files=None, **overrides):
    files = dict(SAMPLE_FILES if files is None else files)
    return {
        "files": files,
        "revision": digest(files),
        "repo_id": "repo-A",
        "workspace": "tenant-A",
        "actor": "developer-A",
        "prompt": SAMPLE_PROMPT,
        "provider": "openai",
        "model": "example-model",
        "route_id": "internal-route-handle-A",
        "excluded_paths": [],
        **overrides,
    }


def test_preview_matches_original_flow_but_wire_format_never_forwards_metadata():
    data = inputs()
    original = deepcopy(data)
    result = prepare(**data)
    files, task = data["files"], data["prompt"]
    graph = indexer.build_index(files)
    refs = indexer.search(files, graph, task)
    hints = impact.planning_hints(graph, refs)
    evidence = [{**ref, "snippet": ref["snippet"][:1100]} for ref in refs]
    preview = result.preview
    assert result.files == files and result.files is not files
    assert result.graph == graph and result.refs == refs
    assert re.fullmatch("[0-9a-f]{64}", preview["digest"])
    assert preview == {
        "digest": preview["digest"],
        "provider": "openai",
        "model": "example-model",
        "revision": data["revision"],
        "file_count": len(files),
        "excluded_paths": [],
        **hints,
        "evidence": evidence,
        "limits": {"files": 6, "characters": 26000, "per_file": 11000},
    }
    wire = planning_payload(task, {**preview, "private": "not-allowed"})
    expected = {"task": task, **hints, "evidence": evidence}
    assert json.dumps(wire, ensure_ascii=False) == json.dumps(expected, ensure_ascii=False)
    assert data == original
    wire["inventory"].clear()
    wire["evidence"][0]["snippet"] = "changed"
    assert planning_payload(task, preview) == expected
    assert result.refs == refs


def test_exclusions_reindex_before_retrieval_and_isolate_evidence(monkeypatch):
    files = {
        "logic.py": "def calculate(value):\n    return value + 1\n",
        "dashboard.py": "from logic import calculate\n",
        "tests/test_logic.py": "from logic import calculate\n",
        "private.py": "# calculate calculate private-only-needle\nfrom logic import calculate\n",
        "tests/test_private.py": "from private import calculate\n",
    }
    excluded = ["tests/test_private.py", "private.py"]
    allowed = {k: v for k, v in files.items() if k not in excluded}
    expected_graph = indexer.build_index(allowed)
    expected_refs = indexer.search(allowed, expected_graph, "calculate")
    original_build = indexer.build_index
    original_search = indexer.search
    seen = []

    def guarded_build(subset):
        assert subset == allowed
        seen.append("build")
        return original_build(subset)

    def guarded_search(subset, graph, query):
        assert subset == allowed and graph == expected_graph
        seen.append("search")
        return original_search(subset, graph, query)

    monkeypatch.setattr(indexer, "build_index", guarded_build)
    monkeypatch.setattr(indexer, "search", guarded_search)
    data = inputs(
        files,
        prompt="calculate",
        excluded_paths=excluded,
        route_id="https://private.invalid/hidden?token=never-disclosed",
    )
    original = deepcopy(data)
    result = prepare(**data)
    assert data == original and seen == ["build", "search"]
    assert result.files == allowed and result.graph == expected_graph
    assert result.refs == expected_refs
    preview = result.preview
    assert preview["file_count"] == 5
    assert preview["excluded_paths"] == ["private.py", "tests/test_private.py"]
    assert set(preview["inventory"]) == allowed.keys()
    assert preview["candidate_tests"] == ["tests/test_logic.py"]
    assert all(set(edge) <= allowed.keys() for edge in preview["import_edges"])
    serialized = json.dumps(preview)
    for marker in (
        "private-only-needle",
        "private.invalid",
        "never-disclosed",
        data["workspace"],
        data["repo_id"],
        data["actor"],
    ):
        assert marker not in serialized
    plan = json.dumps(planning_payload(data["prompt"], preview))
    assert all(path not in plan for path in excluded)


def test_long_unicode_evidence_is_trimmed_in_preview_only():
    source = "# anchor_probe " + "仓" * 1600 + "\n"
    data = inputs({"topic.py": source}, prompt="anchor_probe")
    result = prepare(**data)
    assert result.files["topic.py"] == source
    assert result.refs[0]["snippet"] == source.rstrip("\n")
    assert result.preview["evidence"][0]["snippet"] == source[:1100]
    result.preview["evidence"][0]["snippet"] = ""
    assert result.refs[0]["snippet"] == source.rstrip("\n")


def test_reserve_pins_across_inventory_and_evidence_cutoffs():
    # Both user-selected files normally lose even to the 100th candidate.
    files = {f"a{i:03}.py": "def target(): return 3\n" for i in range(140)}
    cold, warm = "z/冷门.ts", "z/弱线索.py"
    files[cold] = "\n" * 30 + "export function unused() { return 1 }\n"
    files[warm] = "# unrelated\n" * 500 + "def work():\n    return target\n"
    data = inputs(files, prompt="target")
    original = prepare(**data)
    assert not {cold, warm} & set(original.preview["inventory"])
    assert warm not in [r["path"] for r in indexer.search(files, original.graph, "target", 20)]
    pins = sorted([warm, cold])
    result = prepare(**data, pinned_paths=pins[::-1])
    assert result == prepare(**data, pinned_paths=pins)
    assert result.graph == original.graph and result.files == original.files
    assert result.preview["inventory"] == pins + original.preview["inventory"][:98]
    assert result.refs[2:] == original.refs[:6]
    hits = {r["path"]: r for r in result.refs[:2]}
    assert hits[warm]["symbol"] == "work" and hits[warm]["start"] == 501
    assert hits[cold]["symbol"] == "unused" and hits[cold]["start"] == 31
    for path, ref in hits.items():
        assert ref["snippet"] == "\n".join(files[path].splitlines()[ref["start"] - 1 : ref["end"]])
    assert len(result.refs) == len(result.preview["evidence"]) == 8
    assert result.preview["limits"] == original.preview["limits"]


def test_nonmatching_prompt_yields_only_real_pinned_citations():
    files = {
        "src/main.py": "# Header\ndef invoke(): return True\n",
        "tests/test_entry.py": "from src.main import invoke\n",
        "more.py": "pass\n",
    }
    data = inputs(files, prompt="unmatchedxyz")
    assert not prepare(**data).refs
    result = prepare(**data, pinned_paths=["src/main.py"])
    assert result.refs == [
        dict(path="src/main.py", start=1, end=1, symbol="main.py", snippet="# Header")
    ]
    assert result.preview["candidate_tests"] == ["tests/test_entry.py"]
    assert result.preview["import_edges"] == [["tests/test_entry.py", "src/main.py"]]
    blocked = prepare(
        **{**data, "excluded_paths": ["tests/test_entry.py"]}, pinned_paths=["src/main.py"]
    )
    assert not blocked.preview["candidate_tests"] and not blocked.preview["import_edges"]


@pytest.mark.parametrize("blank", ["", "\t \n\n", "\n" * 70])
def test_blank_pin_refused_instead_of_fabricating_line_numbers(blank):
    data = inputs({"blank.py": blank, "ok.py": "def run(): pass\n"}, prompt="run")
    assert prepare(**data).refs
    with pytest.raises(ValueError, match="空白"):
        prepare(**data, pinned_paths=["blank.py"])


def test_pin_changes_consent_even_if_evidence_inventory_and_budget_identical(monkeypatch):
    data = inputs({"lib.py": "def run(): pass\n"}, prompt="run")
    legacy = prepare(**data)
    assert prepare(**data, pinned_paths=[]) == legacy
    pinned = prepare(**data, pinned_paths=["lib.py"])
    assert legacy.refs == pinned.refs
    assert pinned.preview["inventory"] == legacy.preview["inventory"]
    assert legacy.preview["digest"] != pinned.preview["digest"]
    plan = planning_payload(data["prompt"], pinned.preview)
    assert plan["pinned_paths"] == ["lib.py"]
    plan["pinned_paths"].clear()
    assert pinned.preview["pinned_paths"] == ["lib.py"]
    monkeypatch.setattr(provider, "PIN_GUIDANCE", provider.PIN_GUIDANCE + " changed")
    assert prepare(**data) == legacy
    assert prepare(**data, pinned_paths=["lib.py"]).preview["digest"] != pinned.preview["digest"]


def test_pin_reservation_does_not_bypass_serialized_planning_limit(monkeypatch):
    data = inputs({"焦点.py": "pass"}, prompt="nomatch")
    pins = ["焦点.py"]
    pinned = prepare(**data, pinned_paths=pins)
    payload = planning_payload(data["prompt"], pinned.preview)
    size = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    monkeypatch.setattr(context_scope, "MAX_PLANNING_CHARACTERS", size)
    assert prepare(**data, pinned_paths=pins) == pinned
    monkeypatch.setattr(context_scope, "MAX_PLANNING_CHARACTERS", size - 1)
    with pytest.raises(ValueError, match="预算"):
        prepare(**data, pinned_paths=pins)
    assert prepare(**data).preview["inventory"] == pins


@pytest.mark.parametrize(
    "source,end", [("😀", 1), ("😀\n", 1), ("a\n\n", 2), ("a\r\nb", 2), ("a\nb\n", 2)]
)
def test_whole_window_reports_line_of_last_included_character(source, end):
    result = prepare(**inputs({"lib.md": source}, pinned_paths=["lib.md"]))
    assert result.preview["pinned_windows"] == [
        dict(path="lib.md", start=1, end=end, text=source, truncated=False)
    ]
    assert "pinned_windows" not in planning_payload(SAMPLE_PROMPT, result.preview)
    assert "pinned_windows" not in prepare(**inputs({"lib.md": source})).preview


def test_exact_window_tracks_partial_first_and_last_lines_and_unicode(monkeypatch):
    prefix = "# 环境😀head\n" * 600
    anchor = "def target():\n    return 9\n"
    source = prefix + anchor + "# tail段\n" * 1600
    data = inputs({"lib.py": source}, pinned_paths=["lib.py"], prompt="target")
    result = prepare(**data)
    (window,) = result.preview["pinned_windows"]
    left = len(prefix) - 3500
    right = left + 11000
    assert window == dict(
        path="lib.py",
        text=source[left:right],
        truncated=True,
        start=1 + source[:left].count("\n"),
        end=1 + source[: right - 1].count("\n"),
    )
    assert window["start"] <= result.refs[0]["start"] <= window["end"]
    assert anchor in window["text"]
    assert "tail段" not in str(planning_payload("target", result.preview))
    monkeypatch.setattr(context_scope, "window_offset", lambda *args: left + 1)
    assert prepare(**data).preview["digest"] != result.preview["digest"]


def test_no_silent_shrinking_if_window_budget_changes(monkeypatch):
    data = inputs({"lib.md": "reference"}, pinned_paths=["lib.md"])
    monkeypatch.setattr(context_scope, "MAX_CONTEXT_CHARACTERS", 8)
    with pytest.raises(ValueError, match="预算"):
        prepare(**data)


def test_inventory_and_test_hints_do_not_resurrect_excluded_files():
    files = {f"lib_{i:03}.py": "pass\n" for i in range(140)}
    files["z_core.py"] = "def find_origin(): return 42\n"
    files["tests/test_origin.py"] = "from z_core import find_origin\n"
    excluded = ["lib_000.py", "lib_031.py"]
    result = prepare(**inputs(files, prompt="find_origin", excluded_paths=excluded))
    preview = result.preview
    assert len(preview["inventory"]) == 100
    assert preview["candidate_tests"] == ["tests/test_origin.py"]
    assert set(preview["inventory"]) <= result.files.keys()
    assert {"z_core.py", "tests/test_origin.py"} <= set(preview["inventory"])
    assert all(set(pair) <= set(preview["inventory"]) for pair in preview["import_edges"])


def test_digest_is_order_independent_but_changes_for_every_consent_dimension():
    data = inputs(excluded_paths=["tests/test_refunds.py", "shop/refunds.py"])
    baseline = prepare(**data).preview
    reversed_inputs = {
        **data,
        "files": dict(reversed(data["files"].items())),
        "excluded_paths": list(reversed(data["excluded_paths"])),
    }
    assert prepare(**reversed_inputs).preview == baseline
    for key, alternative in {
        "actor": "developer-B",
        "workspace": "tenant-B",
        "repo_id": "repo-B",
        "prompt": data["prompt"] + " ",
        "model": "other-model",
        "provider": "anthropic",
        "route_id": "internal-route-handle-B",
        "excluded_paths": ["shop/refunds.py"],
    }.items():
        changed = prepare(**{**data, key: alternative})
        assert changed.preview["digest"] != baseline["digest"], key


def test_full_revision_checked_even_when_only_excluded_content_changed():
    data = inputs(excluded_paths=["shop/refunds.py"])
    first = prepare(**data)
    data["files"]["shop/refunds.py"] += "# edited outside disclosure\n"
    with pytest.raises(ValueError, match="快照"):
        prepare(**data)
    second = prepare(**{**data, "revision": digest(data["files"])})
    assert second.files == first.files and second.refs == first.refs
    assert second.preview["digest"] != first.preview["digest"]


@pytest.mark.parametrize(
    ("module", "field"),
    [
        (provider, "PLAN"),
        (provider, "EDIT"),
        (context_scope, "_RULES_VERSION"),
    ],
)
def test_digest_invalidated_by_template_or_disclosure_policy_change(monkeypatch, module, field):
    data = inputs()
    first = prepare(**data)
    monkeypatch.setattr(module, field, getattr(module, field) + " revision")
    second = prepare(**data)
    assert first.preview["digest"] != second.preview["digest"]


def test_digest_binds_actual_preview_not_just_inputs(monkeypatch):
    data = inputs()
    first = prepare(**data)
    old_hints = impact.planning_hints

    def reordered(graph, refs):
        result = old_hints(graph, refs)
        result["inventory"].reverse()
        return result

    monkeypatch.setattr(impact, "planning_hints", reordered)
    second = prepare(**data)
    assert first.preview["digest"] != second.preview["digest"]


@pytest.mark.parametrize(
    "excluded",
    [
        None,
        "a.py",
        ("a.py",),
        {"a.py"},
        [None],
        [1],
        [[]],
        [{}],
        [True],
        ["a.py", "a.py"],
        ["a.py", "b.py"],
        ["A.py"],
        ["a.py "],
        ["./a.py"],
        ["../confidential.py"],
        ["\x00"],
        [r"sub\a.py"],
    ],
)
def test_exclusions_are_exact_list_unique_and_non_exhaustive(excluded):
    with pytest.raises(ValueError) as error:
        prepare(**inputs({"a.py": "x", "b.py": "y"}, excluded_paths=excluded))
    assert re.search(r"[\u4e00-\u9fff]", str(error.value))
    assert "confidential" not in str(error.value)


@pytest.mark.parametrize(
    "key,bad",
    [
        ("files", None),
        ("files", {}),
        ("files", {"hidden.py": 42}),
        ("revision", 123),
        ("repo_id", []),
        ("workspace", False),
        ("actor", None),
        ("prompt", {}),
        ("route_id", None),
        ("model", "https://private.invalid/v1"),
        ("provider", "sk-" + "private" * 5),
        ("model", ""),
        ("prompt", "\ud800"),
    ],
)
def test_invalid_inputs_fail_closed_with_sanitized_messages(key, bad):
    with pytest.raises(ValueError) as error:
        prepare(**{**inputs(), key: bad})
    assert "private" not in str(error.value) and "hidden.py" not in str(error.value)
    assert re.search(r"[\u4e00-\u9fff]", str(error.value))


def test_planner_budget_uses_compact_json_characters_including_escaping():
    data = inputs({"empty.py": ""}, prompt="文")
    first = prepare(**data)
    payload = planning_payload("文", first.preview)
    assert payload["inventory"] == ["empty.py"] and payload["evidence"] == []
    length = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    exactly = "文" * (48_000 - length + 1)
    allowed = prepare(**{**data, "prompt": exactly})
    assert planning_payload(exactly, allowed.preview)["task"] == exactly
    # A quote occupies two serialized characters; the unescaped length is unchanged.
    over = exactly[:-1] + '"'
    with pytest.raises(ValueError, match="预算"):
        prepare(**{**data, "prompt": over})
    with pytest.raises(ValueError, match="预算"):
        planning_payload(over, allowed.preview)
