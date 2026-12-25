"""Dependency comparison through real ZIP upload, import indexing and workspace ACLs."""

from io import BytesIO
from zipfile import ZipFile

import httpx
import pytest
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.store import Repo
from sqlalchemy import event

URL = "/api/compare/dependencies"
DEV, PEER, REVIEWER, OUTSIDE = (c * 32 for c in "abcz")
KEYS = {
    DEV: Principal("local", "Alex", "developer"),
    PEER: Principal("local", "Ben", "developer"),
    REVIEWER: Principal("local", "Casey", "reviewer"),
    OUTSIDE: Principal("other", "Alex", "developer"),
}
MARKER = "PRIVATE_MODULE_BODY_92367"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda *_: pytest.fail("network"))
    cfg = Config(database=f"sqlite:///{tmp_path}/graph.db", demo=False, embedded=False, keys=KEYS)
    with TestClient(create_app(cfg)) as c:
        yield c


def auth(who):
    return {"Authorization": "Bearer " + who}


def modules(**imports):
    return {
        f"{name}.py": f"# {MARKER} {name}\n" + "".join(f"import {dep}\n" for dep in targets.split())
        for name, targets in imports.items()
    }


def upload(c, files, title="graph", who=DEV):
    stream = BytesIO()
    with ZipFile(stream, "w") as z:
        for path in sorted(files, reverse=True):
            z.writestr(path, files[path])
    return (
        c.post("/api/repos", files={"file": (title + ".zip", stream.getvalue())}, headers=auth(who))
        .raise_for_status()
        .json()
    )


def ref(repo):
    return {key: repo[key] for key in ("id", "name", "revision")}


def request(c, base, head, who=DEV):
    return c.get(URL, params={"base": base["id"], "head": head["id"]}, headers=auth(who))


def edges(*pairs):
    return [dict(source=a + ".py", target=b + ".py") for a, b in pairs]


def cycle(route, size, pairs):
    return dict(loop=[name + ".py" for name in route.split()], size=size, pairs=pairs)


def delta(links=(), groups=()):
    return dict(
        edge_count=len(links),
        edges=list(links[:40]),
        pair_count=sum(g["pairs"] for g in groups),
        group_count=len(groups),
        cycles=list(groups[:8]),
    )


def check_both(c, base, head, added, removed, renamed=0):
    for left, right, plus, minus in ((base, head, added, removed), (head, base, removed, added)):
        result = request(c, left, right, REVIEWER).raise_for_status()
        assert result.headers["cache-control"] == "no-store"
        assert MARKER not in result.text and "import " not in result.text
        assert result.json() == dict(
            base=ref(left), head=ref(right), renamed=renamed, added=plus, removed=minus
        )


def test_pair_permissions_one_read_and_distinct_snapshot_identity(client):
    c = client
    files = modules(a="b", b="", c="")
    base = upload(c, files, "first")
    head = upload(c, modules(a="", b="c", c=""), "second", PEER)
    copy = upload(c, files, "copy")
    other = upload(c, files, "other", OUTSIDE)
    assert base["id"] != copy["id"] and base["revision"] == copy["revision"]
    check_both(c, base, copy, delta(), delta())
    query = dict(base=base["id"], head=head["id"])
    assert c.get(URL, params=query).status_code == 401
    assert c.get(URL, headers=auth(DEV), params=dict(base=base["id"])).status_code == 422
    assert request(c, base, base).status_code == 422
    assert request(c, base, {"id": "invalid"}).status_code == 422
    missing = {"id": "f" * 32}
    unknown = request(c, base, missing)
    assert unknown.status_code == 404
    for left, right, actor in (
        (base, other, DEV),
        (other, head, REVIEWER),
        (base, head, OUTSIDE),
        (missing, base, PEER),
    ):
        result = request(c, left, right, actor)
        assert result.status_code == 404 and result.json() == unknown.json()
    assert c.get("/api/tasks", headers=auth(DEV)).json() == []
    with c.app.state.sessions() as db:
        engine = db.get_bind()
    operations = []

    def watch(conn, cursor, sql, params, context, many):
        operations.append(sql.lstrip().split()[0].upper())

    event.listen(engine, "before_cursor_execute", watch)
    try:
        results = [
            request(c, base, head, actor).raise_for_status().json()
            for actor in (DEV, PEER, REVIEWER)
        ]
    finally:
        event.remove(engine, "before_cursor_execute", watch)
    assert operations == ["SELECT"] * 3
    assert (
        results
        == [
            dict(
                base=ref(base),
                head=ref(head),
                renamed=0,
                added=delta(edges(("b", "c"))),
                removed=delta(edges(("a", "b"))),
            )
        ]
        * 3
    )
    assert c.get("/api/tasks", headers=auth(PEER)).json() == []


def test_merge_split_and_intra_component_chord(client):
    # {a,b,c} and {d,e} become mutually reachable: 3*2 new pairs, not C(5,2).
    # The first new edge a->c stays within an old SCC; the witness must skip it.
    before = dict(a="b", b="c", c="a", d="e a", e="d", r="s", s="t", t="r", x="", y="")
    after = dict(before, a="b c", b="c d", s="", x="y", y="x")
    base = upload(client, modules(**before))
    head = upload(client, modules(**after))
    added = delta(
        edges(("a", "c"), ("b", "d"), ("x", "y"), ("y", "x")),
        [cycle("b d a b", 5, 6), cycle("x y x", 2, 1)],
    )
    removed = delta(edges(("s", "t")), [cycle("s t r s", 3, 3)])
    check_both(client, base, head, added, removed)


def test_tied_groups_sort_by_minimum_member_not_first_changed_edge(client):
    before = dict(a="z", z="a", y="a", b="m", m="b", n="b")
    after = dict(before, z="a y", m="b n")
    check_both(
        client,
        upload(client, modules(**before)),
        upload(client, modules(**after)),
        delta(edges(("m", "n"), ("z", "y")), [cycle("z y a z", 3, 2), cycle("m n b m", 3, 2)]),
        delta(),
    )


def test_equal_group_sizes_can_hide_simultaneous_pair_gains_and_losses(client):
    # Two three-node groups on both sides, but c and d have exchanged components.
    base = upload(client, modules(a="b", b="a c", c="b", d="e", e="d f", f="e"))
    head = upload(client, modules(a="b", b="a d", d="b", c="e", e="c f", f="e"))
    gains = delta(
        edges(("b", "d"), ("c", "e"), ("d", "b"), ("e", "c")),
        [cycle("b d b", 3, 2), cycle("c e c", 3, 2)],
    )
    losses = delta(
        edges(("b", "c"), ("c", "b"), ("d", "e"), ("e", "d")),
        [cycle("b c b", 3, 2), cycle("d e d", 3, 2)],
    )
    check_both(client, base, head, gains, losses)


def test_shortest_witness_ignores_longer_lexicographic_path(client):
    # e -> b -> f -> a is longer; among the equally short e -> d/c -> a choose c.
    before = dict(a="", b="f", c="a", d="a", e="d c b", f="a")
    base = upload(client, modules(**before))
    head = upload(client, modules(**dict(before, a="e")))
    check_both(client, base, head, delta(edges(("a", "e")), [cycle("a e c a", 6, 15)]), delta())


def test_only_rewiring_edges_within_same_scc_changes_no_pairs(client):
    base = upload(client, modules(a="b", b="c", c="a"))
    head = upload(client, modules(a="c", c="b", b="a"))
    check_both(
        client,
        base,
        head,
        delta(edges(("a", "c"), ("b", "a"), ("c", "b"))),
        delta(edges(("a", "b"), ("b", "c"), ("c", "a"))),
    )


def test_unique_rename_aligns_both_edge_ends_but_reports_each_side_in_its_own_paths(client):
    original = modules(legacy="core", core="legacy", x="legacy", s="legacy")
    changed = modules(core="fresh x", x="fresh", s="")
    changed["fresh.py"] = original["legacy.py"]
    base = upload(client, original)
    head = upload(client, changed)
    # core <-> legacy remains core <-> fresh, while x joins that component.
    check_both(
        client,
        base,
        head,
        delta(edges(("core", "x")), [cycle("core x fresh core", 3, 2)]),
        delta(edges(("s", "legacy"))),
        renamed=1,
    )


def test_unchanged_duplicate_source_disqualifies_rename(client):
    base_files = modules(legacy="core", core="legacy")
    base_files["spare.py"] = base_files["legacy.py"]
    head_files = modules(core="fresh")
    head_files["spare.py"] = head_files["fresh.py"] = base_files["legacy.py"]
    base = upload(client, base_files)
    head = upload(client, head_files)
    check_both(
        client,
        base,
        head,
        delta(edges(("core", "fresh"), ("fresh", "core")), [cycle("core fresh core", 2, 1)]),
        delta(edges(("core", "legacy"), ("legacy", "core")), [cycle("core legacy core", 2, 1)]),
    )


def test_totals_include_hidden_rows_and_entirely_new_or_deleted_components(client):
    # The group with the highest pair count is outside the first 40 visible edges.
    graph = {}
    links = []
    groups = []
    for i in range(13):
        size = 6 if i == 12 else 4
        ring = [f"group{i:02}_{j}" for j in range(size)]
        for name, nxt in zip(ring, ring[1:] + ring[:1], strict=True):
            graph[name] = nxt
            links.append((name, nxt))
        groups.append(cycle(" ".join([*ring, ring[0]]), size, size * (size - 1) // 2))
    base = upload(client, modules(unrelated=""))
    head = upload(client, modules(unrelated="", **graph))
    expected = delta(edges(*links), [groups[-1], *groups[:-1]])
    assert (expected["edge_count"], expected["group_count"], expected["pair_count"]) == (54, 13, 87)
    check_both(client, base, head, expected, delta())


@pytest.mark.parametrize("damage", ["source", "target", "duplicate", "self", "fanout", "revision"])
def test_stored_graph_damage_is_not_silently_ignored_or_echoed(client, damage):
    names = [f"mod{i:02}" for i in range(33)]
    files = modules(hub=" ".join(names[:32]), **dict.fromkeys(names, ""))
    base = upload(client, files)
    head = upload(client, files)
    assert len(base["edges"]) == 32
    assert request(client, base, head).raise_for_status().json()["added"] == delta()
    with client.app.state.sessions.begin() as db:
        row = db.get(Repo, base["id"])
        links = list(row.graph["edges"])
        if damage == "revision":
            row.revision = "0" * 64
        elif damage == "fanout":
            links.extend(edges(("hub", names[-1])))
        elif damage == "duplicate":
            links.append(dict(links[0]))
        elif damage == "self":
            links[0] = dict(links[0], target="hub.py")
        else:
            links[0] = {**links[0], damage: "MISSING_PRIVATE_PATH.py"}
        row.graph = dict(row.graph, edges=links)
    for left, right in ((base, head), (head, base)):
        result = request(client, left, right, REVIEWER)
        assert result.status_code == 409 and set(result.json()) == {"detail"}
        assert MARKER not in result.text and "MISSING_PRIVATE_PATH" not in result.text
        assert request(client, left, right, OUTSIDE).status_code == 404
