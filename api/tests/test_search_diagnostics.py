"""Explanations must reconstruct the ranker, not plausible post-hoc keyword labels."""

from copy import deepcopy
from math import log

import pytest
from fastapi.testclient import TestClient
from repomind.api import create_app, seed
from repomind.config import Config, Principal
from repomind.indexer import build_index, diagnose, search
from repomind.sample import SAMPLE_FILES, SAMPLE_PROMPT
from repomind.store import Repo
from sqlalchemy import select

MODES = ("full", "lexical", "body")
REF = ("path", "symbol", "start", "end", "snippet")


def plain(hit):
    return {k: hit[k] for k in REF}


def trace(files, q, mode="full", limit=20):
    return diagnose(files, build_index(files), q, mode, limit)


def check_trace(view):
    assert view["matched"] <= view["candidates"]
    assert len(view["results"]) <= min(20, view["matched"])
    seen = set()
    for rank, row in enumerate(view["results"], 1):
        assert row["rank"] == rank and 1 <= row["raw_rank"] <= view["matched"]
        assert row["raw_rank"] not in seen
        seen.add(row["raw_rank"])
        parts = [item["contribution"] for item in row["terms"]]
        assert len(parts) <= 8 and parts == sorted(parts, reverse=True)
        assert row["omitted"] >= 0 and bool(row["omitted"]) == bool(row["omitted_contribution"])
        assert all(item["term"] in view["terms"] for item in row["terms"])
        raw = sum(parts) + row["omitted_contribution"]
        assert row["direct"] == pytest.approx(raw * row["multiplier"] + 6 * row["exact"], abs=1e-10)
        assert row["score"] == row["direct"] + row["graph"] > 0
        assert bool(row["via"]) == bool(row["graph"])
        if view["mode"] != "full":
            assert not row["graph"]
        if view["mode"] == "body":
            assert row["multiplier"] == 1 and row["kinds"] == ["body"]
            assert not row["exact"] and not any(t["expanded"] for t in row["terms"])


@pytest.mark.parametrize(
    "q",
    [
        "discount_for",
        "  shop/pricing.py ",
        "优惠",
        "退款状态",
        SAMPLE_PROMPT,
        "def",
        "不存在的专用标记 unknownIdentifier1234",
        "",
        " \t\n",
        "2_000 0",
        "TEST_ORDER",
        "OrderStatus",
    ],
)
def test_default_parity_and_no_diagnostic_fields_in_agent_evidence(q):
    files = deepcopy(SAMPLE_FILES)
    index = build_index(files)
    pristine = deepcopy(index)
    for mode in MODES:
        result = diagnose(files, index, q, mode, limit=8)
        assert result["mode"] == mode
        check_trace(result)
        if mode == "full":
            legacy = search(files, index, q)
            assert [plain(row) for row in result["results"]] == legacy
            assert all(set(row) == set(REF) for row in legacy)
    assert files == SAMPLE_FILES and index == pristine


def test_hand_calculated_bm25_and_symbol_precedes_path():
    # Single chunk, term appears twice, length exactly average. Path and symbol
    # both match; a field bonus is not paid twice.
    files = {"orchard.py": "def orchard():\n    return 'orchard'\n"}
    lexical = trace(files, "orchard", "lexical")["results"][0]
    body = trace(files, "orchard", "body")["results"][0]
    idf = log(1 + 0.5 / 1.5)
    expected = idf * 2 * 2.2 / (2 + 1.2)
    assert body["direct"] == pytest.approx(expected)
    assert lexical["terms"][0]["fields"] == ["body", "symbol", "path"]
    assert lexical["terms"][0]["contribution"] == pytest.approx(expected + 1.25 * idf)
    assert lexical["direct"] == pytest.approx(expected + 1.25 * idf + 6)


def test_path_only_field_and_dictionary_origin_are_tracked():
    files = {"discount/utils.py": "def subtotal(value):\n    return value\n"}
    assert not trace(files, "优惠", "body")["results"]
    row = trace(files, "优惠")["results"][0]
    assert row["terms"][0]["expanded"] is True
    assert row["terms"][0]["fields"] == ["path"]
    assert row["terms"][0]["contribution"] == pytest.approx(0.85 * 0.55 * log(4 / 3))
    assert not trace(files, "优惠 discount")["results"][0]["terms"][0]["expanded"]


def test_graph_only_hops_direction_limit_and_test_preference():
    files = {
        "hub.py": "import library\ndef beacon():\n    return 1\n",
        "library.py": "import distant\n",
        "distant.py": "value=0\n",
        "tests/test_hub.py": "import hub\n",
        "consumers.py": "import hub\ndef calculate():\n    return 0\n",
    }
    for mode in ("lexical", "body"):
        assert [r["path"] for r in trace(files, "beacon", mode)["results"]] == ["hub.py"]
    result = trace(files, "beacon")
    check_trace(result)
    assert result["matched"] == 4
    paths = {r["path"]: r for r in result["results"]}
    assert "distant.py" not in paths
    assert paths["hub.py"]["via"] is None
    for target, direction in [
        ("library.py", "imports"),
        ("tests/test_hub.py", "imported_by"),
        ("consumers.py", "imported_by"),
    ]:
        row = paths[target]
        assert row["direct"] == 0 and not row["terms"] and not row["kinds"]
        assert row["via"] == dict(path="hub.py", direction=direction)
        assert row["graph"] == pytest.approx(
            paths["hub.py"]["direct"] * (0.36 if "test" in target else 0.22)
        )


def test_multiple_roots_add_only_the_winning_origin():
    files = {
        "a.py": "import shared\ndef alpha():\n    return 'alpha'\n",
        "b.py": "import shared\ndef beta():\n    return 'beta'\n",
        "shared.py": "data = 2\n",
    }
    result = trace(files, "alpha beta")
    check_trace(result)
    direct = {r["path"]: r["direct"] for r in result["results"] if r["direct"]}
    via = [r for r in result["results"] if r["graph"]]
    assert len(via) == 1 and via[0]["path"] == "shared.py"
    assert via[0]["graph"] == pytest.approx(max(direct.values()) * 0.22)
    assert direct[via[0]["via"]["path"]] == max(direct.values())


def test_span_diversity_is_distinct_from_sort_by_score():
    files = {"core.py": "def promo():\n    return 'promo'\ndef promo_more():\n    return 'promo'\n"}
    files.update({f"part{i}.py": f"x = 'promo {i}'" for i in range(5)})
    result = trace(files, "promo")
    check_trace(result)
    first = result["results"][:4]
    assert len(set(r["path"] for r in first)) == 4
    assert any(r["rank"] != r["raw_rank"] for r in first)
    assert any(r["path"] == "core.py" and r["raw_rank"] == 2 for r in result["results"][4:])


@pytest.mark.parametrize(
    "q,factor",
    [("flag", 0.64 * 0.57), ("flag test", 0.64), ("flag test alpha beta gamma delta", 0.64 * 0.70)],
)
def test_test_file_and_file_chunk_penalties(q, factor):
    row = trace({"tests/test_f.py": "flag = 2\n"}, q)["results"][0]
    assert row["multiplier"] == pytest.approx(factor)


@pytest.mark.parametrize("mode", MODES)
def test_bounded_explanation_retains_exact_omitted_contribution(mode):
    query = " ".join(f"phrase{i}" for i in range(150))
    files = {f"docs/{i}.md": query for i in range(24)}
    result = trace(files, query, mode, 300)
    check_trace(result)
    assert len(result["terms"]) == 96
    assert result["matched"] == result["candidates"] == 24
    assert len(result["results"]) == 20
    assert all(row["omitted"] == 88 for row in result["results"])


def test_empty_or_unusable_input_and_invalid_mode():
    assert trace({}, "x") == dict(mode="full", matched=0, candidates=0, terms=[], results=[])
    assert trace(SAMPLE_FILES, "quote", limit=0)["results"] == []
    with pytest.raises(ValueError):
        trace(SAMPLE_FILES, "quote", "unsupported")


@pytest.fixture
def instance(tmp_path):
    cfg = Config(
        database=f"sqlite:///{tmp_path}/api.db",
        demo=False,
        embedded=False,
        keys={
            "writer": Principal("Studio", "Alex", "developer"),
            "reader": Principal("Studio", "Morgan", "reviewer"),
            "foreign": Principal("Other", "Alex", "developer"),
        },
    )
    with TestClient(create_app(cfg)) as c:
        seed(cfg, c.app.state.sessions)
        with c.app.state.sessions() as db:
            rid = db.scalar(select(Repo.id))
        yield c, f"/api/repos/{rid}/search"


def auth(who):
    return {"Authorization": "Bearer " + who}


def test_api_does_not_mix_workspaces_or_create_tasks(instance):
    c, base = instance
    path = base + "/diagnose"
    data = {"query": "退款"}
    before = c.get("/api/tasks", headers=auth("writer")).json()
    assert c.post(path, json=data).status_code == 401
    foreign = c.post(path, json=data, headers=auth("foreign"))
    missing = c.post("/api/repos/absent/search/diagnose", json=data, headers=auth("writer"))
    assert missing.status_code == foreign.status_code == 404
    assert missing.json() == foreign.json()
    ordinary = (
        c.get(base, params={"q": data["query"]}, headers=auth("writer")).raise_for_status().json()
    )
    for who in ("reader", "writer"):
        response = c.post(path, json=data, headers=auth(who)).raise_for_status()
        assert "no-store" in response.headers["cache-control"]
        result = response.json()
        assert len(result["results"]) == 8 and result["matched"] > 8
        assert [plain(row) for row in result["results"]] == ordinary
        for mode in MODES:
            other = (
                c.post(path, json=dict(data, mode=mode), headers=auth(who))
                .raise_for_status()
                .json()
            )
            assert other["mode"] == mode
            check_trace(other)
    assert c.get("/api/tasks", headers=auth("writer")).json() == before


@pytest.mark.parametrize(
    "bad",
    [
        dict(query="  "),
        dict(query="x" * 1501),
        dict(query="x", mode="unknown"),
        dict(query=[]),
        dict(query="x", limit=50),
        dict(query="x", workspace="Other"),
    ],
)
def test_api_rejects_invalid_filters(instance, bad):
    c, base = instance
    assert c.post(base + "/diagnose", json=bad, headers=auth("reader")).status_code == 422
