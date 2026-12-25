"""Conservative public Python API compatibility hints, using syntax only."""

from __future__ import annotations

import ast
import io
import re
import tokenize
from collections import Counter, defaultdict


def _exports(tree):
    """Track importable names and public class methods, excluding local definitions."""
    result = defaultdict(list)

    def collect(nodes, parent=()):
        for node in nodes:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            name = node.name
            if name.startswith("_") and not (parent and name == "__init__"):
                continue
            if name.startswith("test") and not isinstance(node, ast.ClassDef):
                continue
            key = (*parent, name)
            result[key].append(node)
            if isinstance(node, ast.ClassDef):
                collect(node.body, key)

    collect(tree.body)
    return result


def compatibility(before, after):
    old_routes, new_routes = _routes(before), _routes(after)
    for key, row in old_routes.items():
        if key not in new_routes:
            yield "API_ROUTE", row, "既有 HTTP 方法与路径组合消失，请检查客户端兼容性。", "before"
    old, new = _exports(before), _exports(after)
    for name, defs in old.items():
        if name not in new:
            # Removing a class already covers its members.
            if len(name) == 1 or name[:-1] in new:
                yield "API_REMOVED", defs[0].lineno, "公开定义消失或改名，请检查调用方。", "before"
            continue
        if len(defs) != 1 or len(new[name]) != 1:
            if [ast.dump(x) for x in defs] != [ast.dump(x) for x in new[name]]:
                yield (
                    "API_OVERLOAD",
                    new[name][0].lineno,
                    "同名公开定义发生改变，请人工核实重载。",
                    "after",
                )
            continue
        left, right = defs[0], new[name][0]
        if type(left) is not type(right):
            yield "API_KIND", right.lineno, "公开定义的类别或同步调用方式发生变化。", "after"
            continue
        if isinstance(left, ast.ClassDef):
            continue
        for code, message in _changed_parameters(left, right):
            yield code, right.lineno, message, "after"


def _shape(node):
    args = node.args
    ordered = [a.arg for a in (*args.posonlyargs, *args.args)]
    named = {a.arg for a in (*args.args, *args.kwonlyargs)}
    mandatory = set(ordered[: len(ordered) - len(args.defaults)])
    mandatory.update(a.arg for a, d in zip(args.kwonlyargs, args.kw_defaults) if d is None)
    return ordered, named, mandatory


def _binding(node):
    return {getattr(d, "id", getattr(d, "attr", None)) for d in node.decorator_list} & {
        "staticmethod",
        "classmethod",
        "property",
    }


def _changed_parameters(old, new):
    a, kw, must = _shape(old)
    b, allowed, required = _shape(new)
    if _binding(old) != _binding(new):
        yield "API_BINDING", "方法绑定方式发生变化，请检查静态方法、类方法或属性访问。"
    if required - must:
        yield "API_REQUIRED", "出现新的必填参数，旧调用可能缺少参数。"
    if kw - allowed:
        yield "API_KEYWORD", "既有关键字参数不再显式接受，检查改名或改为仅限位置传参。"
    if len(b) < len(a):
        yield "API_POSITIONAL", "可显式传入的位置参数数量减少。"
    elif a != b[: len(a)] and set(a).issubset(b):
        yield "API_ORDER", "位置参数次序改变，旧调用可能绑定到错误字段。"
    if (old.args.vararg and not new.args.vararg) or (old.args.kwarg and not new.args.kwarg):
        yield "API_VARIADIC", "取消可变参数，请核查既有调用约定。"


_HTTP = {"get", "post", "delete", "put", "patch", "options", "head", "trace"}
_ROUTERS = {"fastapi": {"FastAPI", "APIRouter"}, "flask": {"Flask", "Blueprint"}}


def _routes(tree):
    """Literal verb decorators on module-scope, explicitly constructed router objects."""
    constructors = set()
    modules = {}
    receivers = set()
    routes = {}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and not node.level and node.module in _ROUTERS:
            constructors.update(
                a.asname or a.name for a in node.names if a.name in _ROUTERS[node.module]
            )
        if isinstance(node, ast.Import):
            modules.update({a.asname or a.name: a.name for a in node.names if a.name in _ROUTERS})
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
        ):
            receiver = node.targets[0].id
            receivers.discard(receiver)
            if isinstance(node.value, ast.Call):
                f = node.value.func
                if (isinstance(f, ast.Name) and f.id in constructors) or (
                    isinstance(f, ast.Attribute)
                    and isinstance(f.value, ast.Name)
                    and f.attr in _ROUTERS.get(modules.get(f.value.id), set())
                ):
                    receivers.add(receiver)
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for call in node.decorator_list:
            if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
                continue
            verb = call.func.attr
            obj = call.func.value
            if verb not in _HTTP or not isinstance(obj, ast.Name) or obj.id not in receivers:
                continue
            arg = (
                call.args[0]
                if call.args
                else next((k.value for k in call.keywords if k.arg in {"path", "rule"}), None)
            )
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                routes[verb, arg.value] = call.lineno
    return routes


_SUPPRESS = re.compile(
    r"#\s*(?:(?:ruff|flake8)\s*:\s*)?(?:noqa\b|nosec\b|type\s*:\s*ignore\b|"
    r"pyright\s*:\s*ignore\b|pragma\s*:\s*no\s*(?:cover|branch)\b|pylint\s*:\s*disable\b)",
    re.IGNORECASE,
)


def _directives(text):
    # Use the tokenizer to distinguish real suppression comments from strings or doc examples.
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type == tokenize.COMMENT and _SUPPRESS.match(tok.string):
            yield tok.line.strip(), tok.start[0]


def suppressions(old, new):
    seen = Counter(key for key, _ in _directives(old))
    for key, line in _directives(new):
        if seen[key]:
            seen[key] -= 1
        else:
            yield line
