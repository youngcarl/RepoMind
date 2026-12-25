"""Advisory Python test comparison. No imports of inspected code or test execution."""

from __future__ import annotations

import ast
from collections import defaultdict
from dataclasses import dataclass
from typing import Literal, TypedDict

from .indexer import is_complex_python
from .proposal import Proposal
from .snapshots import digest

_LIMIT = 80
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_SKIP_MARKS = {"skip", "skipIf", "skipUnless", "skipif", "xfail", "expectedFailure"}
Signal = Literal[
    "removed",
    "fewer_assertions",
    "skip_added",
    "trivial_added",
    "unreachable_added",
    "empty_added",
    "ambiguous",
]


class TestSide(TypedDict):
    start: int
    end: int
    assertions: int


class TestChange(TypedDict):
    path: str
    name: str
    before: TestSide | None
    after: TestSide | None
    signals: list[Signal]


class TestChanges(TypedDict):
    task_id: str
    repo_id: str
    revision: str
    patch_sha256: str
    candidate_revision: str
    changed: list[str]
    unparsed: list[str]
    omitted: int
    items: list[TestChange]


def _name(value):
    if isinstance(value, ast.Attribute):
        return value.attr
    if isinstance(value, ast.Name):
        return value.id
    return ""


def _same(a, b):
    # Repeated function calls are not evidence of a self-comparison.
    return isinstance(a, (ast.Name, ast.Constant)) and ast.dump(a) == ast.dump(b)


def _trivial(value):
    if isinstance(value, ast.Constant):
        return bool(value.value)
    if isinstance(value, ast.Compare) and len(value.ops) == 1:
        return isinstance(value.ops[0], (ast.Eq, ast.Is)) and _same(
            value.left, value.comparators[0]
        )
    return False


@dataclass
class _Counts:
    assertions: int = 0
    skips: int = 0
    trivial: int = 0
    unreachable: int = 0

    def record(self, node, dead):
        if isinstance(node, ast.Assert):
            self.trivial += _trivial(node.test)
        elif isinstance(node, ast.Call):
            name = _name(node.func)
            args = node.args
            if name in ("skipTest", "skip", "xfail"):
                self.skips += 1
                return
            if name in ("assertEqual", "assertIs") and len(args) >= 2:
                self.trivial += _same(args[0], args[1])
            elif name == "assertTrue" and args:
                self.trivial += _trivial(args[0])
            elif name == "assertFalse" and args and isinstance(args[0], ast.Constant):
                self.trivial += not bool(args[0].value)
            elif not (name.startswith("assert") or name in ("raises", "warns", "fail")):
                return
        else:
            return
        self.assertions += 1
        self.unreachable += dead

    def walk(self, nodes, dead=False):
        # A return affects later siblings in this suite, not an enclosing if/loop.
        for node in nodes:
            if not isinstance(node, ast.AST) or isinstance(
                node, (*_FUNCTIONS, ast.ClassDef, ast.Lambda)
            ):
                continue
            self.record(node, dead)
            for _, child in ast.iter_fields(node):
                if isinstance(child, list):
                    self.walk(child, dead)
                elif isinstance(child, ast.AST):
                    self.walk([child], dead)
            if isinstance(node, ast.Return):
                dead = True


def _skips(node):
    return sum(
        _name(d.func if isinstance(d, ast.Call) else d) in _SKIP_MARKS for d in node.decorator_list
    )


@dataclass(frozen=True)
class _Definition:
    key: tuple[str, int]
    start: int
    end: int
    counts: _Counts


def _definitions(source):
    if is_complex_python(source):
        raise ValueError
    groups = defaultdict(list)

    def collect(nodes, prefix="", inherited=0):
        for fn in nodes:
            if isinstance(fn, ast.ClassDef):
                collect(fn.body, prefix + fn.name + ".", inherited + _skips(fn))
            elif isinstance(fn, _FUNCTIONS) and fn.name.startswith("test"):
                counts = _Counts(skips=inherited + _skips(fn))
                counts.walk(fn.body)
                start = fn.decorator_list[0].lineno if fn.decorator_list else fn.lineno
                groups[prefix + fn.name].append(
                    _Definition((ast.dump(fn), inherited), start, fn.end_lineno, counts)
                )

    collect(ast.parse(source).body)
    return groups


def _side(defs):
    if not defs:
        return None
    return TestSide(
        start=defs[0].start, end=defs[-1].end, assertions=sum(d.counts.assertions for d in defs)
    )


def _signals(left, right):
    if len(left) > 1 or len(right) > 1:
        return ["ambiguous"]
    if not right:
        return ["removed"]
    old = left[0].counts if left else _Counts()
    new = right[0].counts
    flags = []
    if new.assertions < old.assertions:
        flags.append("fewer_assertions")
    if new.skips > old.skips:
        flags.append("skip_added")
    if new.trivial > old.trivial:
        flags.append("trivial_added")
    if new.unreachable > old.unreachable:
        flags.append("unreachable_added")
    if not left and not new.assertions:
        flags.append("empty_added")
    return flags


def analyze(proposal: Proposal) -> TestChanges:
    before, after = proposal.before, proposal.after
    changed = sorted(p for p in before if before[p] != after[p])
    items = []
    unparsed = []
    for path in changed:
        if not path.lower().endswith((".py", ".pyi")):
            continue
        try:
            old = _definitions(before[path])
            new = _definitions(after[path])
        except (SyntaxError, RecursionError, ValueError, OverflowError):
            unparsed.append(path)
            continue
        for name in sorted(old.keys() | new.keys()):
            left, right = old[name], new[name]
            if [d.key for d in left] == [d.key for d in right]:
                continue
            items.append(
                TestChange(
                    path=path,
                    name=name,
                    before=_side(left),
                    after=_side(right),
                    signals=_signals(left, right),
                )
            )
    items.sort(key=lambda item: not item["signals"])
    return TestChanges(
        task_id=proposal.task_id,
        repo_id=proposal.repo_id,
        revision=proposal.revision,
        patch_sha256=proposal.patch_sha256,
        candidate_revision=digest(after),
        changed=changed,
        unparsed=unparsed,
        omitted=max(0, len(items) - _LIMIT),
        items=items[:_LIMIT],
    )
