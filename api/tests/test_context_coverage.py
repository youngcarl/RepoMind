"""Ground preflight coverage in the characters that actually fit the preview."""

from __future__ import annotations

from copy import deepcopy
from random import Random

import pytest
from repomind import context_coverage, context_scope
from repomind.evidence_map import LineCoverage, span
from repomind.snapshots import digest


def analyze(prompt, files, *, exclude=(), pins=()):
    prepared = context_scope.prepare(
        files=files,
        revision=digest(files),
        repo_id="R",
        workspace="A",
        actor="member",
        prompt=prompt,
        provider="openai",
        model="fake",
        route_id="fixture",
        excluded_paths=list(exclude),
        pinned_paths=list(pins),
    )
    before = deepcopy(prepared)
    report = context_coverage.report(prepared, prompt)
    assert before == prepared and prepared.preview["digest"] == report.digest
    assert context_coverage.report(prepared, prompt) == report
    return report


@pytest.mark.parametrize(
    ("raw", "kind", "key"),
    [
        ("请核对`my team/票价.py`", "path", "my team/票价.py"),
        (r"取值 src\lib\fees.py。", "path", "src/lib/fees.py"),
        ("处理 ./lib/a.ts", "path", "lib/a.ts"),
        ("更新 .\\x.py", "path", "./x.py"),
        ("检查API getOrderTotal", "symbol", "getOrderTotal"),
        ("quick_fix(v)", "symbol", "quick_fix"),
        ("请处理 apply(x)", "symbol", "apply"),
        ("请处理 `应用折扣`", "symbol", "应用折扣"),
        ("更新 `Ledger.charge()`", "symbol", "Ledger.charge"),
        ("refactor Account.run", "symbol", "Account.run"),
        ("调整 `$compute`", "symbol", "$compute"),
        ("缺少 invoice.SQL", "path", "invoice.SQL"),
    ],
)
def test_extract_explicit_reference(raw, kind, key):
    refs = context_coverage.mentions(raw)
    assert list(refs) == [(kind, key)]
    assert refs[kind, key] in raw


@pytest.mark.parametrize(
    "query",
    [
        "调整退款规则，保持单测通过。",
        "Just count the number of updates.",
        "only `123` and `some words`",
        "0102 500 22.5",
        "`bad/../name.py` `/absolute/path.ts`",
        " " * 250,
    ],
)
def test_no_automatic_ordinary_word_or_numeric_guesses(query):
    assert not context_coverage.mentions(query)


def test_normalized_reference_deduplication_cap_and_first_spelling():
    prompt = r"one\fees.py `one/fees.py` `run` run() `Run` "
    prompt += " ".join(f"source_{i}" for i in range(23))
    result = analyze(prompt, {"nonmatch.py": "pass"})
    assert len(result.items) == 16 and result.omitted == 10
    assert [i.mention for i in result.items[:3]] == [r"one\fees.py", "run", "Run"]
    assert all(i.total == 0 and i.state == "missing" and not i.candidates for i in result.items)


def test_basename_filter_preserves_root_disambiguation():
    files = {
        path: "def quote():\n    return 42\n"
        for path in ["order.py", *[f"x{i}/order.py" for i in range(9)]]
    }
    prompt = "`order.py` `./order.py` `x1/order.py` `quote`"
    a, b, c, d = analyze(prompt, files, exclude=["x2/order.py"]).items
    for item in [a, d]:
        assert item.total == 9 and item.state == "ambiguous"
        assert [x.path for x in item.candidates] == [
            "order.py",
            "x0/order.py",
            "x1/order.py",
            "x3/order.py",
            "x4/order.py",
        ]
    assert b.total == c.total == 1
    assert b.candidates[0].path == "order.py" and c.candidates[0].path == "x1/order.py"
    assert analyze(prompt, files, exclude=["order.py"]).items[1].state == "missing"


def test_hidden_source_cannot_influence_results_except_for_bound_digest():
    files = {
        "z.py": "def price(x): return x\n",
        "a.py": "class Noisy:\n    def price(self): return 0",
    }
    q = "检查 `price` 和 `Noisy.price`"
    a = analyze(q, files, exclude=["a.py"])
    b = analyze(q, {**files, "a.py": "# completely different\n"}, exclude=["a.py"])
    assert a.items == b.items and a.digest != b.digest
    assert [i.state for i in a.items] == ["unique", "missing"]


def test_multiple_symbols_in_one_file_do_not_share_coverage():
    text = (
        "class Cart:\n    def cost(self): return 1\nclass Invoice:\n    def cost(self): return 2\n"
    )
    a, b = analyze("检查 `cost` 和 `Cart.cost`", {"fee.py": text}).items
    assert a.total == 2 and a.state == "ambiguous"
    assert [i.symbol for i in a.candidates] == ["Cart.cost", "Invoice.cost"]
    assert a.candidates[0] == b.candidates[0] and b.candidates[0].start == 2


def test_inventory_entry_is_not_a_snippet_or_an_edit_window():
    report = analyze("请查看 `flat.bin.py` `empty.py`", {"flat.bin.py": " \n\n", "empty.py": ""})
    for item in report.items:
        c = item.candidates[0]
        assert c.planning == c.reserved == "none" and not c.pinned and not c.can_pin
    assert (report.items[1].candidates[0].start, report.items[1].candidates[0].end) == (0, 0)


@pytest.mark.parametrize(
    "size,plan", [(1099, "full"), (1100, "full"), (1101, "partial"), (1360, "partial")]
)
def test_midline_truncation_counts_unicode_characters_and_not_final_lf(size, plan):
    body = "def known_total(): return 1 #"
    text = body + "界" * (size - len(body)) + "\n"
    row = analyze("检查 known_total", {"fees.py": text}, pins=["fees.py"]).items[0].candidates[0]
    assert (row.start, row.end) == (1, 1) and row.planning == plan
    assert row.reserved == "full" and row.pinned and not row.can_pin


def test_symbol_coverage_aggregates_disjoint_chunks_not_just_first_match():
    text = "def long_formula():\n" + "    # padding\n" * 384 + "    return 3\n"
    row = (
        analyze("review long_formula", {"rates.py": text}, pins=["rates.py"]).items[0].candidates[0]
    )
    assert (row.start, row.end) == (1, 386)
    assert row.planning == "partial" and row.reserved == "full"


def test_character_union_matches_independent_mask():
    rng = Random(191)
    source = "一二三\n\nabcd\n    \n𐐀\t!\nZ"
    offsets = [0]
    for line in source.splitlines(keepends=True):
        offsets.append(offsets[-1] + len(line))
    for _ in range(500):
        start = rng.randint(1, len(offsets) - 1)
        end = rng.randint(start, len(offsets) - 1)
        wanted = {i for i in range(offsets[start - 1], offsets[end]) if source[i] != "\n"}
        masks = []
        groups = []
        for _ in range(2):
            shown = set()
            spans = []
            for _ in range(rng.randint(0, 7)):
                a = rng.randint(0, len(source))
                b = rng.randint(a, len(source))
                spans.append(span("x.py", source, a, source[a:b]))
                shown.update(range(a, b))
            groups.append(spans)
            masks.append("none" if not wanted & shown else "full" if wanted <= shown else "partial")
        assert LineCoverage(source, *groups).measure([(start, end)]) == tuple(masks)
