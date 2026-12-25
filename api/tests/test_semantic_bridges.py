"""Synthetic test bed for statically linked behavior context; no model or network."""

import pytest
from repomind import indexer
from repomind import semantic_bridges as bridge


def pick(
    files,
    prompt="Focus: quote_total\nRound the invoice",
    refs=None,
    inventory=None,
    pins=("shop/core.py",),
):
    return bridge.choose(
        files,
        indexer.build_index(files),
        refs or [],
        prompt,
        list(pins),
        list(files) if inventory is None else inventory,
    )


def example():
    return {
        "shop/core.py": (
            "from .money import bank_round as exact\n"
            "class Checkout(PriceAPI):\n"
            "    def quote_total(self, price):\n        return exact(price)\n"
        ),
        "shop/money.py": "def bank_round(x):\n    return round(x, 2)",
        "shop/export.py": (
            "from .core import Checkout\n"
            "def as_csv(row):\n    return str(Checkout().quote_total(row))"
        ),
        "online/price.py": "class Online(PriceAPI):\n    def quote_total(self, x): return x",
        "shop/log.py": "from .core import Checkout\n# quote_total(invoice)\na='bank_round()'",
        "shop/reset.py": "def invoice(): return 3",
    }


def test_imported_helper_alias_consumer_and_cross_package_sibling():
    files = example()
    found = pick(files)
    assert found == ["shop/export.py", "shop/money.py", "online/price.py"]
    assert pick(dict(reversed(files.items()))) == found


def test_omitted_inventory_entries_cannot_return_even_with_refs():
    files = example()
    assert pick(
        files,
        inventory=["shop/core.py", "shop/log.py", "shop/money.py", "missing.py"],
        refs=[{"path": "shop/export.py"}],
    ) == ["shop/money.py"]
    assert pick(files, inventory=[]) == []
    assert pick(files, pins=[]) == []
    assert pick(files, pins=("shop/core.py", "shop/money.py")) == [
        "shop/export.py",
        "online/price.py",
    ]


@pytest.mark.parametrize(
    "name",
    [
        "tests/charge.py",
        "shop/test_price.py",
        "shop/tests_price.py",
        "shop/price_test.py",
        "shop/price_spec.py",
        "shop/tests/__init__.py",
        "shop/conftest.py",
        "tests.py",
        "shop/examples/price.py",
        "shop/setup.py",
        "shop/fixtures/price.py",
        "shop/no.py.txt",
        "../exposed.py",
        ".venv/price.py",
    ],
)
def test_non_source_and_out_of_bounds_files_are_not_used(name):
    files = example()
    files[name] = files.pop("shop/export.py")
    graph = {"edges": [{"source": name, "target": "shop/core.py"}]}
    assert name not in bridge.choose(files, graph, [], "quote_total", ["shop/core.py"], list(files))


def test_plain_mentions_unrelated_import_and_generic_sibling_are_not_evidence():
    files = {
        "shop/core.py": "class Price:\n    def get(self, key): return self.values[key]",
        "shop/store.py": "class Store:\n    def get(self, key): return 1",
        "shop/mail.py": "from .core import Price\n# get('key')\nitem = 'Price.get()'",
        "shop/text.py": "def show():\n    return {'get': 'Price'}",
    }
    assert not pick(files, prompt="Focus: get Price\nFix wrong price")


def test_import_alias_in_consumer_with_refs_and_incomplete_graph():
    files = {
        "shop/core.py": "def quote_total(x): return x\ndef format_csv(x): return x",
        "other/shop_client.py": "from shop.core import quote_total as cost\nasync def main(): return cost(4)",
        "shop/format.py": "def main(): return format_csv(3)",
    }
    assert bridge.choose(
        files,
        {},
        [{"path": "shop/core.py", "symbol": "quote_total"}],
        "fix rounding",
        ["shop/core.py"],
        list(files),
    ) == ["other/shop_client.py"]


def test_generic_inherited_implementation_allowed_when_base_and_method_match():
    files = {
        "shop/core.py": "from .base import Formatter\nclass Bill(Formatter):\n    def render(self): pass",
        "shop/base.py": "class Formatter:\n    def render(self): pass",
        "shop/view.py": "class User:\n    def render(self): pass",
    }
    assert pick(files, prompt="Focus: render Bill") == ["shop/base.py"]


def test_syntax_errors_complexity_nonexecution_and_cap():
    files = {
        "shop/core.py": "def quote_total(x): return x",
        "shop/invalid.py": "def quote_total(:",
        "shop/complex.py": "quote_total(" + "(" * 130 + "0" + ")" * 131,
    }
    for n in range(5):
        files[f"shop/a{n}.py"] = (
            "raise AssertionError('never import')\ndef collect(): return quote_total(1)"
        )
    assert pick(files) == [f"shop/a{n}.py" for n in range(3)]
    files["shop/core.py"] = "def quote_total("
    assert not pick(files)


def source_block(content):
    return "# unrelated 中文\r\n" * 120 + content + "\r\n" + "# unrelated 中文\r\n" * 120


def test_focus_contiguous_decorated_definition_crlf_and_alias():
    src = source_block("@cached\r\ndef bank_round(x):\r\n    return round(x, 2)")
    excerpt = bridge.focus(src, "Focus: quote_total\nIssue", example()["shop/core.py"], 105)
    assert len(excerpt) <= 105 and excerpt in src
    assert "@cached\r\ndef bank_round(x):\r\n    return round(x, 2)" in excerpt


def test_focus_deep_callsite_in_long_consumer():
    src = "from shop.core import quote_total as total\n\ndef render():\n" + source_block(
        "    return total(99)"
    )
    text = bridge.focus(src, "Focus: quote_total\nIssue", "def quote_total(x):", 80)
    assert len(text) <= 80 and text in src and "return total(99)" in text


@pytest.mark.parametrize("limit", [-1, 0, 1, 32, 512])
def test_focus_always_bounded_when_unparseable(limit):
    src = " \r\n💡 broken expression: (\r\n" * 5
    assert bridge.focus(src, "", "", limit) == src[: max(0, limit)]


def test_unrelated_mapping_get_is_not_a_contract_consumer():
    files = {
        "shop/core.py": "class Bill:\n    def get(self): pass",
        "shop/other.py": "from .core import Bill\ndef use(data): return data.get('x')",
    }
    assert pick(files, prompt="Focus: get Bill") == []


def test_graph_and_prompt_text_alone_cannot_expand_unboundedly(monkeypatch):
    sources = {"shop/core.py": "def quote_total(x): return x"}
    sources.update({f"shop/f{n}.py": "# quote_total()\ndef quiet(): pass" for n in range(100)})
    parsed = []
    original = bridge._regions

    def traced(text):
        parsed.append(text)
        return original(text)

    monkeypatch.setattr(bridge, "_regions", traced)
    assert pick(sources) == []
    assert len(parsed) <= 1 + bridge._MAX_PARSE


def test_generic_name_with_explicit_focus_keeps_class_override():
    src = source_block("class Bill(Printf):\r\n    def render(self): return 1")
    text = bridge.focus(src, "Focus: render\nWrong formatting", "", 80)
    assert "def render(self):" in text
