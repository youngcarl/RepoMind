"""Check baseline Python calls against proposed argument shapes, never loading target code."""

from __future__ import annotations

import ast
from collections import Counter
from dataclasses import dataclass, field
from inspect import Parameter, Signature
from typing import Literal, TypedDict

from .indexer import is_complex_python
from .proposal import Proposal
from .snapshots import digest

Status = Literal[
    "incompatible", "async_changed", "removed", "compatible", "unknown", "baseline_invalid"
]
_LIMIT = 60
_CALLS = 30
_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)
_RANK = {
    "incompatible": 0,
    "async_changed": 0,
    "removed": 0,
    "unknown": 1,
    "baseline_invalid": 2,
    "compatible": 3,
}


class CallSite(TypedDict):
    path: str
    line: int
    status: Status


class FunctionShape(TypedDict):
    line: int
    signature: str


class FunctionImpact(TypedDict):
    path: str
    name: str
    before: FunctionShape
    after: FunctionShape | None
    calls: list[CallSite]
    omitted: int


class CallImpact(TypedDict):
    task_id: str
    repo_id: str
    revision: str
    patch_sha256: str
    candidate_revision: str
    changed: list[str]
    unparsed: list[str]
    omitted: int
    items: list[FunctionImpact]


class _Default:
    def __repr__(self):
        return "..."


_DEFAULT = _Default()


@dataclass(frozen=True)
class _Shape:
    line: int
    signature: Signature
    asynchronous: bool
    decorated: bool

    def display(self, name):
        prefix = "async " if self.asynchronous else ""
        return FunctionShape(line=self.line, signature=f"{prefix}{name}{self.signature}")


def _shape(fn):
    args = fn.args
    parameters = []

    def add(arg, kind, optional=False):
        parameters.append(
            Parameter(arg.arg, kind, default=_DEFAULT if optional else Parameter.empty)
        )

    positional = args.posonlyargs + args.args
    for i, arg in enumerate(positional):
        kind = (
            Parameter.POSITIONAL_ONLY
            if i < len(args.posonlyargs)
            else Parameter.POSITIONAL_OR_KEYWORD
        )
        add(arg, kind, i >= len(positional) - len(args.defaults))
    if args.vararg:
        add(args.vararg, Parameter.VAR_POSITIONAL)
    for arg, default in zip(args.kwonlyargs, args.kw_defaults, strict=True):
        add(arg, Parameter.KEYWORD_ONLY, default is not None)
    if args.kwarg:
        add(args.kwarg, Parameter.VAR_KEYWORD)
    return _Shape(
        fn.lineno,
        Signature(parameters),
        isinstance(fn, ast.AsyncFunctionDef),
        bool(fn.decorator_list),
    )


def _read(source):
    if is_complex_python(source):
        raise ValueError
    return ast.parse(source)


def _definitions(tree):
    result = {}
    for fn in tree.body:
        if isinstance(fn, _DEFS) and not fn.name.startswith("_"):
            if fn.name in result:
                # Overloads, dispatch and later redefinitions are ambiguous.
                raise ValueError
            result[fn.name] = _shape(fn)
    return result


def _accepts(signature, count, keywords):
    # On Python 3.12, bind rejects f(x=2) for f(x=1, /, **options).
    # At runtime the positional slot uses its default and options receives x.
    # Filter only these extra keys; any missing required positions still fail.
    if keywords and any(p.kind == Parameter.VAR_KEYWORD for p in signature.parameters.values()):
        positional_only = {
            p.name for p in signature.parameters.values() if p.kind == Parameter.POSITIONAL_ONLY
        }
        keywords = tuple(k for k in keywords if k not in positional_only)
    try:
        signature.bind(*([None] * count), **dict.fromkeys(keywords))
        return True
    except TypeError:
        return False


@dataclass
class _Change:
    before: _Shape
    after: _Shape | None
    sites: list[CallSite] = field(default_factory=list)
    cache: dict = field(default_factory=dict)

    def classify(self, call):
        if self.before.decorated or (self.after and self.after.decorated):
            return "unknown"
        if any(isinstance(a, ast.Starred) for a in call.args) or any(
            k.arg is None for k in call.keywords
        ):
            return "unknown"
        keys = tuple(k.arg for k in call.keywords)
        if len(keys) != len(set(keys)):
            return "unknown"
        count = len(call.args)
        key = (count, keys)
        if key not in self.cache:
            if not _accepts(self.before.signature, count, keys):
                status = "baseline_invalid"
            elif self.after is None:
                status = "removed"
            elif not _accepts(self.after.signature, count, keys):
                status = "incompatible"
            elif self.before.asynchronous != self.after.asynchronous:
                status = "async_changed"
            else:
                status = "compatible"
            self.cache[key] = status
        return self.cache[key]


def _bound(body):
    """Bound names in one lexical scope. Never resolve a shadowed import by spelling."""
    names = Counter()
    pending = list(body)
    while pending:
        node = pending.pop()
        if isinstance(node, (*_DEFS, ast.ClassDef)):
            names[node.name] += 1
        elif isinstance(node, ast.alias):
            names[node.asname or node.name.split(".")[0]] += 1
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            names[node.id] += 1
        elif isinstance(node, ast.arg):
            names[node.arg] += 1
        elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and node.name:
            names[node.name] += 1
            pending.extend(ast.iter_child_nodes(node))
        elif not isinstance(node, ast.Lambda):
            pending.extend(ast.iter_child_nodes(node))
    return names


def _lookup(files, module):
    base = module.replace(".", "/")
    for prefix in ("", "src/"):
        for suffix in ("/__init__.py", ".py"):
            path = prefix + base + suffix
            if path in files:
                return path
    return None


def _aliases(files, path, tree):
    """Top-level module references, including explicit aliases and relative imports."""
    targets = {}
    bindings = _bound(tree.body)
    if "*" in bindings:
        return {}
    for node in tree.body:
        if isinstance(node, _DEFS) and bindings[node.name] == 1:
            targets[node.name] = (path, node.name)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                components = path.split("/")
                if node.level >= len(components):
                    continue
                module = ".".join(components[: -node.level] + ([module] if module else []))
            for alias in node.names:
                name = alias.asname or alias.name
                if bindings[name] == 1:
                    targets[name] = (_lookup(files, module), alias.name)
                    child = _lookup(files, module + "." + alias.name)
                    if child:
                        targets[name + "."] = (child, None)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if bindings[alias.asname or alias.name.split(".")[0]] == 1:
                    targets[(alias.asname or alias.name) + "."] = (_lookup(files, alias.name), None)
    return targets


def _scan(tree, aliases, changes):
    """Collect first, so a partial scan cannot leave witnesses for an unparsed file."""
    result = []
    stack = [(tree, frozenset())]
    while stack:
        node, shadowed = stack.pop()
        if isinstance(node, (*_DEFS, ast.ClassDef, ast.Lambda)):
            body = [node.body] if isinstance(node, ast.Lambda) else node.body
            fields = body if isinstance(node, ast.ClassDef) else [node.args, *body]
            shadowed = shadowed.union(_bound(fields))
            if "*" in shadowed:
                continue
            stack.extend((part, shadowed) for part in reversed(body))
            continue
        if isinstance(node, ast.Call):
            root = node.func
            attrs = []
            while isinstance(root, ast.Attribute):
                attrs.append(root.attr)
                root = root.value
            if isinstance(root, ast.Name) and root.id not in shadowed:
                target = aliases.get(root.id)
                if attrs:
                    qual = ".".join([root.id, *reversed(attrs[1:])]) + "."
                    target = (aliases.get(qual, (None, None))[0], attrs[0])
                if target in changes:
                    result.append((changes[target], node))
        stack.extend((part, shadowed) for part in reversed(list(ast.iter_child_nodes(node))))
    return result


def _compare(before, after, changed):
    changes = {}
    unparsed = set()
    for path in changed:
        if not path.endswith(".py"):
            continue
        try:
            old = _definitions(_read(before[path]))
            new = _definitions(_read(after[path]))
        except (ValueError, RecursionError, SyntaxError, OverflowError):
            unparsed.add(path)
            continue
        for name, left in old.items():
            right = new.get(name)
            if (
                right is None
                or left.signature != right.signature
                or left.asynchronous != right.asynchronous
            ):
                changes[path, name] = _Change(left, right)
    if changes:
        for path in sorted(before):
            if not path.endswith(".py") or path in unparsed:
                continue
            try:
                tree = _read(before[path])
                for change, call in _scan(tree, _aliases(before, path, tree), changes):
                    change.sites.append(
                        CallSite(path=path, line=call.lineno, status=change.classify(call))
                    )
            except (ValueError, RecursionError, SyntaxError, OverflowError):
                unparsed.add(path)
    return changes, unparsed


def analyze(proposal: Proposal) -> CallImpact:
    before, after = proposal.before, proposal.after
    changed = sorted(p for p in before if before[p] != after[p])
    changes, unparsed = _compare(before, after, changed)
    items = []
    for (path, name), change in sorted(changes.items()):
        calls = sorted(change.sites, key=lambda c: (_RANK[c["status"]], c["path"], c["line"]))
        items.append(
            FunctionImpact(
                path=path,
                name=name,
                before=change.before.display(name),
                after=change.after.display(name) if change.after else None,
                calls=calls[:_CALLS],
                omitted=max(0, len(calls) - _CALLS),
            )
        )
    items.sort(key=lambda row: _RANK[row["calls"][0]["status"]] if row["calls"] else 4)
    return CallImpact(
        task_id=proposal.task_id,
        repo_id=proposal.repo_id,
        revision=proposal.revision,
        patch_sha256=proposal.patch_sha256,
        candidate_revision=digest(after),
        changed=changed,
        unparsed=sorted(unparsed),
        items=items[:_LIMIT],
        omitted=max(0, len(items) - _LIMIT),
    )
