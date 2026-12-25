import pytest
from repomind.grounded import GAP
from repomind.regression_risk import assess


def score(before, after):
    return assess({"mod.py": before}, [dict(path="mod.py", before=before, after=after)])


@pytest.mark.parametrize(
    "before,after,expected",
    [
        ("x = 1", "x = (1) # new comment", (8, ("no_effect",))),
        ("# note", "# fixed", (8, ("no_effect",))),
        ("def f(x=2): pass", "def f(x): pass", (6, ("api_break",))),
        ("def f(x): pass", "def f(x, y=None): pass", (0, ())),
        ("def f(x): pass", "async def f(x): pass", (6, ("api_break",))),
        ("def f(x=1): pass", "def f(x=2): pass", (4, ("default_changed",))),
        (
            "class C:\n    def f(self, *, a=1): pass",
            "class C:\n    def f(self, *, a=0): pass",
            (4, ("default_changed",)),
        ),
        ("def f(x): return g(x)", "def f(x): return 42", (5, ("constant_result",))),
        ("data = load()", "data = []", (5, ("constant_result",))),
        ("data = load()", "data = other()", (0, ())),
        ("if x: return y\nreturn z", "return z", (2, ("branch_loss",))),
    ],
)
def test_signals(before, after, expected):
    assert score(before, after) == expected


@pytest.mark.parametrize(
    "kind", ["", " Exception", " (ValueError, BaseException)", " builtins.Exception"]
)
def test_only_new_unconditional_broad_suppression(kind):
    old = f"try:\n    run()\nexcept{kind}:\n    "
    assert score(old + "raise", old + "return None") == (6, ("swallowed_error",))
    assert score(old + "pass", old + "return None") == (0, ())
    assert score(old + "raise", old + "raise ValueError") == (0, ())


def test_focused_handling_and_preserved_computation():
    original = "def f(x):\n    return lookup(x)"
    after = (
        "def f(x):\n    try:\n        value = lookup(x)\n"
        "    except KeyError:\n        return 0\n    return value"
    )
    assert score(original, after) == (0, ())


def test_simultaneous_edits_not_sequential_replacements():
    sources = {"mod.py": "def f(x=1): return lookup(x)"}
    edits = [
        dict(path="mod.py", before="x=1", after="x=lookup(x)"),
        dict(path="mod.py", before="lookup(x)", after="x"),
    ]
    assert assess(sources, edits) == assess(sources, edits[::-1]) == (4, ("default_changed",))
    assert sources["mod.py"] == "def f(x=1): return lookup(x)"


def test_process_separate_visible_pieces_once_per_signal():
    text = "broken(" + GAP + "    def f(x=1): return x" + GAP + "def g(y=2): return y"
    edits = [
        dict(path="mod.py", before="x=1", after="x=3"),
        dict(path="mod.py", before="y=2", after="y=4"),
    ]
    assert assess({"mod.py": text}, edits) == (4, ("default_changed",))
    assert score("broken(" + GAP + "return x", "fixed") == (0, ())


def test_no_op_requires_all_changes_to_be_known_and_equivalent():
    sources = {"a.py": "s = '# variable'", "b.py": "# unchanged"}
    edits = [
        dict(path="a.py", before="variable", after="constant"),
        dict(path="b.py", before="unchanged", after="modified"),
    ]
    assert assess(sources, edits) == (0, ())
    assert assess({"b.py": sources["b.py"]}, edits) == (0, ())
    assert score("unclosed(", "other(") == (0, ())
    assert score("x=1" + " + 1" * 600, "x=2") == (0, ())


def test_churn_excludes_unchanged_anchor_lines_and_additions():
    old = "".join(f"a{i} = 0\n" for i in range(50))
    assert score(old, old.replace("a1 = 0", "a1 = 1")) == (0, ())
    assert score(old, old + old.replace("a", "b")) == (0, ())
    assert score(old, old.replace("= 0", "= 1")) == (2, ("broad_rewrite",))


def test_no_execution_or_source_in_labels():
    original = "raise RuntimeError('private')\ndef f(): return compute()"
    changed = "raise RuntimeError('private')\ndef f(): return 'private'"
    assert score(original, changed) == (5, ("constant_result",))


def test_signal_order_limits_and_unknowns():
    before = "def compute(x=2): return lookup(x) + 1"
    after = "def compute(x=0): return -1"
    assert score(before, after) == (9, ("constant_result", "default_changed"))
    assert score("x = " + "1" * 9000, "x = 0") == (0, ())
    assert assess({}, []) == (0, ())
    source = {"script.js": "value = load()"}
    edit = dict(path="script.js", before="load()", after="0")
    assert assess(source, [edit]) == (0, ())
    assert assess(source, [edit] * 7) == (0, ())
