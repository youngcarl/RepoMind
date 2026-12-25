"""Focused identifier diagnostics, independent of any evaluation fixtures or labels."""

from copy import deepcopy

import httpx
import pytest
from fastapi.testclient import TestClient
from repomind import identifier, indexer
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.snapshots import digest
from repomind.store import Repo, uid

_FILES = {
    "collections/rooms.py": "def archive_guest_pass(ticket):\n    return ticket.expired\n",
    "visits.py": "from collections.rooms import archive_guest_pass\n"
    "def visitor_count(tickets):\n    return sum(not archive_guest_pass(t) for t in tickets)\n",
    "wall.py": "def paint():\n    return 'archive_guest_pass'\n",
}


def chunk(name, path="lib/filters.py"):
    return {"symbol": name, "path": path}


@pytest.mark.parametrize(
    ("query", "rule", "field", "value"),
    [
        ("archiveguestpass", "compact", "symbol", 7.0),
        ("如何执行 archive-guest_pass？", "compact", "symbol", 7.0),
        ("ＡｒｃｈｉｖｅＧｕｅｓｔＰａｓｓ", "compact", "symbol", 7.0),
        ("AGP", "initials", "symbol", 4.5),
        ("archiveGuetsPass", "typo", "symbol", 4.0),
        ("archiveGuestPas", "typo", "symbol", 4.0),
        ("archiveGuestPassx", "typo", "symbol", 4.0),
        ("archiveGueztPass", "typo", "symbol", 4.0),
        ("lib/filters", "suffix", "path", 9.0),
        ("LIB\\Filters.py", "suffix", "path", 9.0),
        ("filters", "compact", "path", 5.0),
        ("filterx", "typo", "path", 3.0),
    ],
)
def test_match_rule_and_field_are_auditable(query, rule, field, value):
    target = chunk("Registry.archive_guest_pass")
    result = identifier.align([target], query)
    assert list(result) == [0]
    evidence = result[0]
    assert evidence["rule"] == rule and evidence["field"] == field
    assert evidence["contribution"] == value and evidence["query"]
    assert evidence["target"] == target[field]
    assert identifier.align([target], query, rules={rule}) == result
    assert identifier.align([target], query, rules=set()) == {}


def test_only_best_explanation_is_added_and_ties_are_stable():
    chunks = [chunk("archive_guest_pass"), chunk("archiveGuestPass")]
    query = "AGP archiveguestpass archive_guest_pass archiveguestpass"
    hits = identifier.align(chunks, query)
    assert set(hits) == {0, 1}
    assert all(h["query"] == "archiveguestpass" and h["contribution"] == 7 for h in hits.values())
    hits = identifier.align(chunks, query + " lib/filters.py")
    assert all(h["rule"] == "suffix" and h["contribution"] == 9 for h in hits.values())


def test_literal_name_suppresses_speculative_alternatives():
    chunks = [chunk("cleanRows"), chunk("clearRows")]
    assert identifier.align(chunks, "cleaXRows") == {}
    hits = identifier.align(chunks, "clean_rows")
    assert list(hits) == [0] and hits[0]["rule"] == "compact"
    assert identifier.align(chunks, "clean_rows", rules={"typo"}) == {}
    assert identifier.align([chunk("archive_guest_pass"), chunk("addGuestPhoto")], "AGP") == {}
    hits = identifier.align([chunk("archive_guest_pass"), chunk("AGP")], "AGP")
    assert list(hits) == [1] and hits[1]["rule"] == "compact"


@pytest.mark.parametrize(
    ("symbol", "query"),
    [
        ("archiveGuestPass", "agp"),
        ("archiveGuestPass", "archiveFuzzPass"),
        ("setCache", "SC"),
        ("merge", "merga"),
        ("findVersion2", "findVersion3"),
        ("sendBillV1", "SBV"),
        ("abc", "abc"),
        ("ab", "AB"),
        ("draw_card", ""),
        ("draw_card", "绘制卡片"),
        ("draw_card", " " * 1500 + "draw_card"),
        ("x" * 81, "x" * 81),
    ],
)
def test_short_ambiguous_numeric_or_out_of_budget_tokens_are_not_guessed(symbol, query):
    assert identifier.align([chunk(symbol)], query) == {}


def test_limits_and_pseudo_symbols():
    assert identifier.align([chunk("x" * 80)], "x" * 80)[0]["rule"] == "compact"
    assert not identifier.align(
        [chunk("draw_card")], " ".join(f"word{i}" for i in range(24)) + " drawcard"
    )
    leaf = chunk("rooms.py", "lib/travel/rooms.py")
    assert identifier.align([leaf], "rooms")[0]["field"] == "path"
    assert not identifier.align([leaf], "avel/rooms", rules={"suffix"})
    assert not identifier.align([leaf], "../travel/rooms", rules={"suffix"})
    assert identifier.align([leaf], "travel/rooms.", rules={"suffix"})[0]["field"] == "path"
    assert (
        identifier.align([chunk("draw", "lib/archive_guest_pass.py")], "AGP")[0]["contribution"]
        == 3.5
    )


def test_opt_in_scores_are_additive_and_do_not_change_ordinary_ranking():
    index = indexer.build_index(_FILES)
    snapshot = deepcopy(index)
    default = indexer.diagnose(_FILES, index, "archive_guest_pass")
    assert default == indexer.diagnose(_FILES, index, "archive_guest_pass", mode="full")
    assert default["results"] and all(
        "alignment" not in h and "identifier" not in h for h in default["results"]
    )
    ordinary = {(h["path"], h["start"]): h for h in default["results"]}
    result = indexer.diagnose(_FILES, index, "archive_guest_pass", mode="identifier")
    assert result["mode"] == "identifier" and result["results"]
    boosted = []
    for hit in result["results"]:
        assert hit["score"] == pytest.approx(hit["direct"] + hit["graph"] + hit["identifier"])
        previous = ordinary.get((hit["path"], hit["start"]))
        if previous:
            assert hit["direct"] == pytest.approx(previous["direct"])
            assert hit["graph"] == pytest.approx(previous["graph"])
        if hit["alignment"] is not None:
            boosted.append(hit["path"])
            assert hit["identifier"] == hit["alignment"]["contribution"]
        else:
            assert hit["identifier"] == 0
    assert boosted == ["collections/rooms.py"]
    assert index == snapshot and default == indexer.diagnose(_FILES, index, "archive_guest_pass")


def test_alignment_only_hits_do_not_propagate_to_importers_or_body_mentions():
    graph = indexer.build_index(_FILES)
    # Use a single adjacent transposition in an otherwise concatenated name.
    query = "archiveguetspass"
    assert graph["edges"]
    assert not indexer.diagnose(_FILES, graph, query, "full")["results"]
    response = indexer.diagnose(_FILES, graph, query, "identifier")
    (hit,) = response["results"]
    assert hit["path"] == "collections/rooms.py"
    assert hit["alignment"]["rule"] == "typo"
    assert hit["score"] == hit["identifier"] == 4 and hit["direct"] == hit["graph"] == 0
    assert indexer.search(_FILES, graph, query) == []
    assert not indexer.diagnose(_FILES, graph, query, "identifier", limit=0)["results"]
    assert not indexer.diagnose(_FILES, graph, "  ", "identifier")["results"]
    with pytest.raises(ValueError):
        indexer.diagnose(_FILES, graph, query, "unknown")


def test_identifier_api_is_tenant_scoped_read_only_and_explicit(tmp_path, monkeypatch):
    def offline(*args, **kwargs):
        pytest.fail("diagnostic request attempted network access")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", offline)
    tokens = {actor: uid() for actor in ("author", "reviewer", "elsewhere")}
    cfg = Config(
        database=f"sqlite:///{tmp_path}/diagnostics.db",
        demo=False,
        embedded=False,
        keys={
            tokens["author"]: Principal("museum", "Dev", "developer"),
            tokens["reviewer"]: Principal("museum", "Review", "reviewer"),
            tokens["elsewhere"]: Principal("external", "Dev", "developer"),
        },
    )
    headers = {k: {"Authorization": "Bearer " + v} for k, v in tokens.items()}
    rid = uid()
    path = f"/api/repos/{rid}/search/diagnose"
    query = "archiveguestpass"
    body = {"query": query, "mode": "identifier"}
    files = {**_FILES, **{f"copy{i}.py": _FILES["collections/rooms.py"] for i in range(10)}}
    graph = indexer.build_index(files)
    expected = indexer.diagnose(files, graph, query, "identifier", limit=8)
    assert len(expected["results"]) == 8
    with TestClient(create_app(cfg)) as client:
        with client.app.state.sessions.begin() as db:
            db.add(
                Repo(
                    id=rid,
                    workspace="museum",
                    name="fixture",
                    files=files,
                    graph=graph,
                    revision=digest(files),
                )
            )
        assert client.post(path, json=body).status_code == 401
        blocked = client.post(path, json=body, headers=headers["elsewhere"])
        assert blocked.status_code == 404 and "archive_guest_pass" not in blocked.text
        for role in ("author", "reviewer"):
            result = client.post(path, json=body, headers=headers[role])
            assert result.status_code == 200 and result.json() == expected
        standard = client.post(path, json={"query": query}, headers=headers["author"])
        assert standard.json() == indexer.diagnose(files, graph, query, "full", limit=8)
        for bad in ({"query": ""}, {"mode": "unknown"}, {"query": "a" * 1501}, {"rules": ["typo"]}):
            assert (
                client.post(path, json={**body, **bad}, headers=headers["author"]).status_code
                == 422
            )
        assert client.get("/api/tasks", headers=headers["author"]).json() == []
        with client.app.state.sessions() as db:
            assert digest(db.get(Repo, rid).graph) == digest(graph)
