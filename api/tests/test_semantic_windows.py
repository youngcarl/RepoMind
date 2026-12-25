import pytest
from repomind import context_scope, evidence, grounded, indexer, semantic_windows

PATH = "module.py"
PAD = "# filler, intentionally not an implementation\n" * 650


def prepare(source, symbol, size, prompt=""):
    graph = indexer.build_index({PATH: source})
    ref = next(chunk for chunk in graph["chunks"] if chunk["symbol"] == symbol)
    refs = [ref]
    window = context_scope._reserved_windows({PATH: source}, [PATH], refs, size)[0]
    return window, (source, graph, refs, prompt, size)


@pytest.mark.parametrize("size", [11_000, 20_000, 26_000])
def test_whole_primary_helper_consumer_and_exact_receipts(size):
    main = (
        "    @audit\n    async def assign(self, n):\n"
        + "        # 这里保留原始缩进和换行\n" * 300
        + "        self.total = self.normalize(n)\n        return self.total\n"
    )
    helper = "    def normalize(self, n):\n        return int(n)\n"
    consumer = "    def report(self):\n        return self.total + 1"
    source = (
        "class Decoy:\n    def assign(self): return 'wrong class'\n"
        + PAD
        + "class Order:\n"
        + helper
        + PAD
        + main
        + PAD
        + consumer
    )
    win, args = prepare(source, "Order.assign", size, "Focus: assign Order\nIncorrect totals")
    semantic_windows.focus(win, *args)
    text = win["text"]
    assert all(piece in text for piece in (main, helper, consumer))
    assert len(text) <= size and "wrong class" not in text
    assert win["truncated"] and len(win["parts"]) == 3
    pieces = grounded.segments(source, text, win["parts"])
    assert win["start"] == source.count("\n", 0, pieces[0][0]) + 1
    assert win["end"] == len(source.splitlines())
    sources = {PATH: text}
    spans = evidence.editing({PATH: source}, args[2], sources, [PATH], [win])
    assert all(span["pinned"] for span in spans)
    assert [x["characters"] for x in spans] == [len(piece) for _, piece in pieces]
    repeat, params = prepare(source, "Order.assign", size, args[3])
    semantic_windows.focus(repeat, *params)
    assert win == repeat
    with pytest.raises(ValueError):
        evidence.editing({PATH: source}, args[2], {PATH: text + "!"}, [PATH], [win])


def test_plain_caller_and_callee_outweigh_keyword_noise():
    source = (
        "def convert(value): return int(value)\n"
        + PAD
        + "def amount(value): return convert(value)\n"
        + PAD
        + "def noise(): return 'amount convert'\n"
        + PAD
        + "def display(value): return str(amount(value))\n"
    )
    win, args = prepare(source, "amount", 20_000, "Focus: amount\nCorrect amount.")
    semantic_windows.focus(win, *args)
    assert "def convert" in win["text"] and "def display" in win["text"]
    assert "def amount" in win["text"] and "def noise" not in win["text"]
    assert win["text"].count(grounded.GAP) == 2


def test_overrides_stay_in_family():
    source = (
        "class Other:\n    def read(self): return 'unrelated'\n"
        + PAD
        + "class Parent:\n    def read(self): return 'base'\n"
        + PAD
        + "class Child(Parent):\n    def read(self): return 'child'\n"
    )
    win, args = prepare(source, "Child.read", 11_000, "Focus: read Child\nRead.")
    semantic_windows.focus(win, *args)
    assert "'base'" in win["text"] and "'child'" in win["text"]
    assert "'unrelated'" not in win["text"]


@pytest.mark.parametrize(
    ("source", "symbol"),
    [
        ("def first(): pass\n" + PAD + "def last(): pass\n", "first"),
        ("def first(): pass\n" + grounded.GAP + PAD + "def last(): first()\n", "first"),
        ("def first(): pass\n", "first"),
        ("def broken(:\n" + PAD, PATH),
    ],
)
def test_legacy_fallback(source, symbol):
    win, args = prepare(source, symbol, 11_000, "Focus: first\nfirst and last")
    expected = win.copy()
    grounded.split_window(expected, *args)
    semantic_windows.focus(win, *args)
    assert win == expected
