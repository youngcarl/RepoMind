from itertools import permutations
from random import Random

import pytest
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config
from repomind.impact import analyze, is_test_file, planning_hints, review_notes
from repomind.indexer import build_index
from repomind.store import Task


def graph(paths, edges):
    return dict(
        files=[{"path": p, "language": "Python"} for p in paths],
        edges=[{"source": a, "target": b} for a, b in edges],
    )


def test_direction_distance_tests_and_diamonds():
    g = graph(
        ["lib.py", "util.py", "b.py", "a.py", "test_calc.py", "other.py"],
        [
            ("lib.py", "util.py"),
            ("b.py", "lib.py"),
            ("a.py", "lib.py"),
            ("test_calc.py", "a.py"),
            ("test_calc.py", "b.py"),
            ("other.py", "util.py"),
        ],
    )
    result = analyze(g, ["lib.py"])
    assert result["dependencies"] == [dict(source="lib.py", target="util.py")]
    assert [(row["path"], row["distance"]) for row in result["affected"]] == [
        ("a.py", 1),
        ("b.py", 1),
        ("test_calc.py", 2),
    ]
    assert result["affected"][-1]["chain"] == ["test_calc.py", "a.py", "lib.py"]
    assert result["tests"] == ["test_calc.py"]
    assert "间接引用方 1 个" in review_notes(result)


def test_multiple_roots_with_cycle_and_foreign_edge():
    g = graph(
        ["lib", "a", "b", "consumer", "test_ui.py"],
        [
            ("a", "lib"),
            ("b", "a"),
            ("lib", "b"),
            ("b", "b"),
            ("a", "lib"),
            ("consumer", "a"),
            ("consumer", "lib"),
            ("test_ui.py", "consumer"),
            ("lib", "not_in_snapshot"),
            ("not_in_snapshot", "lib"),
        ],
    )
    x = analyze(g, ["lib", "a", "a", "test_ui.py"])
    g["edges"].reverse()
    assert analyze(g, ["test_ui.py", "a", "lib"]) == x
    assert [r["chain"] for r in x["affected"]] == [["b", "a"], ["consumer", "a"]]
    assert x["tests"] == ["test_ui.py"]
    assert len(x["dependencies"]) == 3
    assert "not_in_snapshot" not in str(x)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("src/test_data.py", True),
        ("tests/unit/cart.py", True),
        ("src/__tests__/cart.ts", True),
        ("src/store.test.tsx", True),
        ("src/item.spec.js", True),
        ("lib/payment.test.mts", True),
        ("spec/a.d.cts", False),
        ("worker_test.py", True),
        ("src/contest.py", False),
        ("mytests/app.ts", False),
        ("tests/README.md", False),
        ("tests/conftest.py", False),
        ("tests/__init__.py", False),
        ("tests/foo.d.ts", False),
        ("production/testimony.py", False),
    ],
)
def test_candidate_naming(path, expected):
    assert is_test_file(path) is expected


def test_static_scope_and_missing_file():
    g = build_index({"README.md": "# A sample", "main.py": "pass"})
    result = analyze(g, ["README.md"])
    assert result["affected"] == [] and result["unsupported"] == ["README.md"]
    assert "未覆盖" in review_notes(result)
    for paths in ([], ["outside.py"], ["main.py", "absent.py"]):
        with pytest.raises(ValueError):
            analyze(g, paths)


def test_graph_oracle_random_topologies():
    # A deliberately different reference algorithm (Bellman-Ford relaxation).
    rng = Random(327)
    for n in range(3, 19):
        names = [f"m{i}.py" for i in range(n)]
        edges = [(a, b) for a, b in permutations(names, 2) if rng.random() < 0.22]
        roots = rng.sample(names, 2)
        g = graph(names, edges)
        result = analyze(g, roots)
        distance = {name: 0 if name in roots else n for name in names}
        for _ in names:
            for a, b in edges:
                distance[a] = min(distance[a], 1 + distance[b])
        assert {r["path"]: r["distance"] for r in result["affected"]} == {
            k: v for k, v in distance.items() if 0 < v < n
        }
        for item in result["affected"]:
            chain = item["chain"]
            assert chain[0] == item["path"] and chain[-1] in roots
            assert all(pair in edges for pair in zip(chain, chain[1:]))
            assert len(set(chain)) == len(chain)


def test_chain_bound_and_pr_truncation():
    names = [f"test_{i}.py" for i in range(300)]
    g = graph(names, zip(names[1:], names))
    result = analyze(g, [names[0]])
    assert len(result["affected"]) == 299
    assert result["affected"][-1]["chain"] == names[::-1]
    assert len(result["tests"]) == 300
    text = review_notes(result)
    assert "verification.json" in text and "test_299.py" not in text


def test_planning_hints_recover_distant_tests_without_sending_more_source():
    files = {f"demo/mod{i}.py": "# Unrelated" for i in range(120)}
    files.update(
        {
            "lib.py": "def price(): return 1",
            "service.py": "from lib import price",
            "zz/test_price.py": "from service import price",
        }
    )
    g = build_index(files)
    hints = planning_hints(g, [{"path": "lib.py", "snippet": "not disclosed here"}])
    assert len(hints["inventory"]) == 100
    assert hints["inventory"][:2] == ["lib.py", "zz/test_price.py"]
    assert hints["candidate_tests"] == ["zz/test_price.py"]
    assert ["zz/test_price.py", "service.py"] in hints["import_edges"]
    assert "not disclosed" not in str(hints)
    assert "Unrelated" not in str(hints)
    blank = planning_hints(g, [])
    assert len(blank["inventory"]) == 100 and not blank["import_edges"]


@pytest.mark.parametrize(
    "broken", ["damaged patch", "--- a/old.py\n+++ b/old.py\n@@ -1 +1 @@\n-abc\n+abcd\n"]
)
def test_legacy_or_mismatched_patch_reject_only(tmp_path, broken):
    with TestClient(create_app(Config(database=f"sqlite:///{tmp_path}/x.db", embedded=False))) as c:
        t = c.get("/api/tasks").json()[0]
        with c.app.state.sessions.begin() as db:
            db.get(Task, t["id"]).diff = broken
        url = f"/api/tasks/{t['id']}"
        assert c.get(url + "/impact").status_code == 409
        review = {"X-Demo-Role": "reviewer"}
        for decision, expected in (("approve", 409), ("reject", 200)):
            r = c.post(
                url + "/review", headers=review, json={"decision": decision, "comment": "check"}
            )
            assert r.status_code == expected
        assert c.get(url + "/patch").status_code == 409


def test_task_and_file_api(tmp_path):
    with TestClient(
        create_app(Config(database=f"sqlite:///{tmp_path}/qa.db", embedded=False))
    ) as c:
        task = c.get("/api/tasks").json()[0]
        url = f"/api/tasks/{task['id']}/impact"
        report = c.get(url).raise_for_status().json()
        assert report["roots"] == ["shop/pricing.py", "tests/test_checkout.py"]
        assert report["tests"] == ["tests/test_checkout.py"]
        assert report["affected"] == [
            dict(
                path="shop/checkout.py",
                distance=1,
                chain=["shop/checkout.py", "shop/pricing.py"],
                is_test=False,
            )
        ]
        assert len(report["dependencies"]) == 4
        repo = f"/api/repos/{task['repo_id']}/impact"
        assert c.get(repo, params={"path": "../main.py"}).status_code == 404
        assert c.get(repo).status_code == 422
        assert c.get(repo, params={"path": "README.md"}).json()["unsupported"] == ["README.md"]
        orders = c.get(repo, params={"path": "shop/orders.py"}).json()
        assert len(orders["affected"]) == 5
        assert orders["tests"] == ["tests/test_checkout.py", "tests/test_refunds.py"]
        assert "snippet" not in str(orders)
        assert c.get("/api/tasks/nonexistent/impact").status_code == 404
