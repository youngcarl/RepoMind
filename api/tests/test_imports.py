"""File-level import oracle: each case owns a fresh, synthetic source snapshot."""

from dataclasses import dataclass

import pytest
from repomind.indexer import build_index


@dataclass(frozen=True)
class Case:
    name: str
    entry: str
    body: str
    targets: tuple[str, ...]
    distractors: tuple[str, ...] = ()


CASES = (
    Case(
        "py-dotted-alias",
        "runner.py",
        "import app.data.users as u, app.cache as c",
        ("app/data/users.py", "app/cache.py"),
    ),
    Case(
        "py-multiline",
        "pkg/api.py",
        "from .domain import (\n    invoice as bill,\n    order as purchase,\n)",
        ("pkg/domain/invoice.py", "pkg/domain/order.py"),
        ("pkg/domain/__init__.py",),
    ),
    Case(
        "py-relative-parent",
        "src/app/web/form.py",
        "from ..model import Record as Row",
        ("src/app/model.py",),
    ),
    Case(
        "py-package-attribute",
        "app/home.py",
        "from .shared import VERSION as build",
        ("app/shared/__init__.py",),
    ),
    Case(
        "py-implicit-package",
        "app/worker.py",
        "from . import settings as cfg",
        ("app/settings.py",),
        ("app/__init__.py",),
    ),
    Case(
        "py-package-precedes-file",
        "a.py",
        "import app.policy",
        ("app/policy/__init__.py",),
        ("app/policy.py",),
    ),
    Case("py-stub-package", "cmd.py", "from sdk.types import Row", ("src/sdk/types/__init__.pyi",)),
    Case(
        "py-mixed-package",
        "cmd.py",
        "from store import history, TOTAL",
        ("store/history.py", "store/__init__.py"),
    ),
    Case("py-star", "parser.py", "from src.lexer import *", ("src/lexer.py",)),
    Case(
        "py-no-import",
        "main.py",
        '# import fake\n"""from fake import something"""\nname = "import fake"',
        (),
        ("fake.py",),
    ),
    Case("py-no-root-escape", "app/entry.py", "from .. import x", (), ("x.py",)),
    Case(
        "py-no-alias-guess",
        "a.py",
        "import vendor.framework as local\nfrom sdk import api as local",
        (),
        ("local.py",),
    ),
    Case(
        "js-default-named",
        "ui/page.js",
        "import Logo, { logo as mark } from './logo';",
        ("ui/logo.js",),
    ),
    Case(
        "ts-multiline-type",
        "ui/page.tsx",
        "import type {\n  Profile as Person,\n} from\n './domain.user';",
        ("ui/domain.user.ts",),
    ),
    Case(
        "ts-type-barrel",
        "ui/index.ts",
        "export type { Client as Api } from /* api */ '../client/index.js';",
        ("client/index.ts",),
    ),
    Case(
        "js-export-alias",
        "src/index.js",
        "export * as Toolkit from './tools';\nexport * from './all';",
        ("src/tools/index.js", "src/all.js"),
    ),
    Case(
        "ts-jsx-substitution",
        "src/app.tsx",
        "import Screen from './screen.jsx';",
        ("src/screen.tsx",),
    ),
    Case(
        "ts-module-variants",
        "lib/shared.mts",
        "export {open} from './io.mjs';\nimport legacy = require('./legacy.cjs');",
        ("lib/io.mts", "lib/legacy.cts"),
    ),
    Case("ts-declaration-file", "page.ts", "import type { Account } from './api';", ("api.d.ts",)),
    Case(
        "js-side-effects",
        "main.js",
        'import /* initialize */ "./polyfill.js";\nimport "./layout.css";',
        ("polyfill.js", "layout.css"),
    ),
    Case(
        "js-lazy-static",
        "src/route.js",
        "const view = import(\n  './view.js'\n);\nconst config = require(\n '../config'\n);",
        ("src/view.js", "config/index.js"),
    ),
    Case(
        "js-dynamic-concat",
        "main.js",
        "import('./fake' + kind); require('./fake' + version);",
        (),
        ("fake.js",),
    ),
    Case(
        "js-comment",
        "src/pane.js",
        "/* reference:\n import './ghost'\n*/\nrun(); // require('./ghost')",
        (),
        ("src/ghost.js",),
    ),
    Case(
        "js-inline-comment",
        "src/pane.js",
        "/* require('./ghost') */ import './real';",
        ("src/real.js",),
        ("src/ghost.js",),
    ),
    Case(
        "js-strings",
        "demo.ts",
        """const a = "require('./ghost')";
const b = 'import "./ghost"';
const c = `Template:
export { get } from './ghost'
`;""",
        (),
        ("ghost.ts",),
    ),
    Case(
        "js-nonmodule",
        "main.ts",
        "client.require('./ghost'); loader.import('./ghost'); const from = './ghost';",
        (),
        ("ghost.ts",),
    ),
    Case(
        "js-packages-outside",
        "page.ts",
        "import Foo from '@lib/foo'; import '../foo'; import '/foo';",
        (),
        ("foo.ts", "lib/foo.ts"),
    ),
)


def predicted(case: Case) -> set[str]:
    files = dict.fromkeys(case.targets + case.distractors, "")
    files[case.entry] = case.body
    graph = build_index(files)
    return {edge["target"] for edge in graph["edges"] if edge["source"] == case.entry}


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.name)
def test_static_import_edges(case):
    assert predicted(case) == set(case.targets)


def test_import_edge_benchmark():
    correct = expected = actual = exact = 0
    for case in CASES:
        gold, found = set(case.targets), predicted(case)
        exact += found == gold
        expected += len(gold)
        actual += len(found)
        correct += len(found & gold)
    print(f"exact={exact}/{len(CASES)}, precision={correct}/{actual}, recall={correct}/{expected}")
    assert correct == actual == expected and exact == len(CASES)


def test_edges_bounded_sorted_no_duplicates_or_self_edges():
    paths = [f"part-{i:02}.ts" for i in range(50)]
    imports = [f'import "./{name}";' for name in reversed(paths)]
    files = dict.fromkeys(paths, "")
    files["entry.ts"] = "\n".join(['import "./entry";', *imports, *imports])
    edges = build_index(files)["edges"]
    assert edges == [{"source": "entry.ts", "target": p} for p in paths[:32]]


def test_templates_and_comments_do_not_add_symbols_or_dependencies():
    files = {
        "panel.ts": "/*\nexport const fake = 1;\n*/\n"
        "const message = \x60\nimport './bad'\nfunction phantom() {}\n\x60;\n"
        "const load = () => import('./real', { with: { type: 'json' } });",
        "bad.ts": "",
        "real.ts": "",
    }
    graph = build_index(files)
    assert graph["symbols"] == 2
    assert graph["edges"] == [{"source": "panel.ts", "target": "real.ts"}]


def test_large_unfinished_declaration_does_not_consume_following_imports():
    files = {
        "view.ts": "import { " + "Item, " * 600 + "} from './wide';\n"
        "import { Label } from './narrow';\n/* unclosed import './fake';",
        "wide.ts": "",
        "narrow.ts": "",
        "fake.ts": "",
    }
    assert build_index(files)["edges"] == [{"source": "view.ts", "target": "narrow.ts"}]
