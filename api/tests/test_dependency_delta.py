"""Import delta versus an independent exhaustive reachability oracle."""

import itertools
import random

import pytest
from repomind.dependency_delta import compare, difference, graph
from repomind.snapshots import Snapshot, digest


def snapshot(paths, edges, contents=None):
    files = contents or {p: "# " + p for p in paths}
    return Snapshot(
        "id",
        "repo",
        digest(files),
        files,
        {
            "files": [{"path": p} for p in paths],
            "edges": [dict(source=a, target=b) for a, b in edges],
        },
    )


def distances(paths, edges):
    # Floyd-Warshall, independent of SCC, pair subtraction and BFS.
    dist = {(a, b): (0 if a == b else 1 if (a, b) in edges else 999) for a in paths for b in paths}
    for k in paths:
        for a in paths:
            for b in paths:
                dist[a, b] = min(dist[a, b], dist[a, k] + dist[k, b])
    return dist


def both(dist, a, b):
    return dist.get((a, b), 999) < 999 and dist.get((b, a), 999) < 999


def check(actual, here, other, dist, prior):
    edges = here - other
    assert actual["edges"] == [dict(source=a, target=b) for a, b in sorted(edges)[:40]]
    assert actual["edge_count"] == len(edges)
    paths = sorted({p for p, _ in dist})
    expected = []
    for p in paths:
        group = [q for q in paths if both(dist, p, q)]
        if p != min(group):
            continue
        new = sum(not both(prior, a, b) for a, b in itertools.combinations(group, 2))
        if not new:
            continue
        seed = min((a, b) for a, b in edges if a in group and b in group and not both(prior, a, b))
        expected.append((new, group, seed))
    assert actual["pair_count"] == sum(item[0] for item in expected)
    assert actual["group_count"] == len(expected)
    expected.sort(key=lambda e: (-e[0], e[1][0]))
    for (count, group, seed), proof in zip(expected[:8], actual["cycles"], strict=True):
        assert proof["size"] == len(group) and proof["pairs"] == count
        loop = proof["loop"]
        assert tuple(loop[:2]) == seed
        assert loop[-1] == loop[0] and len(set(loop)) == len(loop) - 1
        assert len(loop) == dist[seed[1], seed[0]] + 2
        assert set(loop) <= set(group)
        assert all(edge in here for edge in itertools.pairwise(loop))


def test_exhaustive_three_vertices_all_4096_directed_graph_pairs():
    paths = ["a", "b", "c"]
    universe = list(itertools.permutations(paths, 2))
    states = []
    for selection in itertools.product((True, False), repeat=len(universe)):
        edges = {x for x, present in zip(universe, selection, strict=True) if present}
        states.append((edges, graph(snapshot(paths, edges)), distances(paths, edges)))
    for (edges, left, dist), (other, right, prior) in itertools.product(states, repeat=2):
        check(difference(left, right, {}), edges, other, dist, prior)


def test_random_splits_merges_and_each_direction_reversed():
    rng = random.Random(7123)
    paths = list("abcdefghijk")
    for _ in range(110):
        before = rng.sample(paths, rng.randrange(1, 12))
        after = rng.sample(paths, rng.randrange(1, 12))
        left = {pair for pair in itertools.permutations(before, 2) if rng.random() < 0.23}
        right = {pair for pair in itertools.permutations(after, 2) if rng.random() < 0.24}
        x = snapshot(before, sorted(left))
        y = snapshot(after, sorted(right))
        forward = compare(x, y)
        backward = compare(y, x)
        assert forward["added"] == backward["removed"]
        assert forward["removed"] == backward["added"]
        a, b = distances(before, left), distances(after, right)
        check(forward["added"], right, left, b, a)
        check(forward["removed"], left, right, a, b)
        x.graph["edges"].reverse()
        y.graph["files"].reverse()
        assert compare(x, y) == forward


def test_moved_component_uses_its_original_names_and_no_double_counting():
    prev = {"a": "A", "b": "B", "c": "C"}
    curr = {"u": "A", "v": "B", "w": "C"}
    x = snapshot(prev, [("a", "b"), ("b", "a"), ("c", "a")], prev)
    y = snapshot(curr, [("u", "v"), ("v", "u"), ("w", "u"), ("v", "w")], curr)
    result = compare(x, y)
    assert result["renamed"] == 3
    assert not result["removed"]["edge_count"]
    assert result["added"]["edges"] == [dict(source="v", target="w")]
    assert result["added"]["cycles"] == [dict(size=3, pairs=2, loop=["v", "w", "u", "v"])]
    assert result["added"] == compare(y, x)["removed"]


def test_existing_cycle_extra_internal_edge_does_not_create_new_pairs():
    paths = list("abc")
    cycle = [("a", "b"), ("b", "c"), ("c", "a")]
    result = compare(snapshot(paths, cycle), snapshot(paths, cycle + [("a", "c")]))
    assert result["added"] == dict(
        edge_count=1, edges=[dict(source="a", target="c")], pair_count=0, group_count=0, cycles=[]
    )


def test_deterministic_shortest_return_path_and_counts_not_loop_length():
    paths = list("abcd")
    previous = [("b", "d"), ("d", "a"), ("b", "c"), ("c", "a")]
    result = compare(snapshot(paths, previous), snapshot(paths, previous + [("a", "b")]))
    assert result["added"]["cycles"] == [dict(loop=list("abca"), pairs=6, size=4)]


def test_long_cycle_beyond_edge_page_in_both_directions():
    paths = [f"n{i:03}" for i in range(300)]
    chain = list(itertools.pairwise(paths))
    current = chain + [(paths[-1], paths[0])]
    out = compare(snapshot(paths, []), snapshot(paths, current))["added"]
    assert out["pair_count"] == 44850
    assert out["group_count"] == 1
    assert out["edge_count"] == 300 and len(out["edges"]) == 40
    assert out["cycles"][0]["loop"] == paths + [paths[0]]
    # The only newly introduced edge starts a witness at the end of the chain.
    other = compare(snapshot(paths, chain), snapshot(paths, current))["added"]
    assert other["cycles"][0]["loop"] == [paths[-1], *paths]


@pytest.mark.parametrize("shuffle", range(4))
def test_order_of_evidence_is_by_pair_count_then_min_path(shuffle):
    paths = [f"{i:03}" for i in range(70)]
    edges = []
    for n in range(0, 60, 2):
        edges.extend([(paths[n], paths[n + 1]), (paths[n + 1], paths[n])])
    big = paths[60:]
    edges.extend(itertools.pairwise(big + [big[0]]))
    random.Random(shuffle).shuffle(edges)
    d = compare(snapshot(paths, []), snapshot(paths, edges))["added"]
    assert d["group_count"] == 31 and d["pair_count"] == 75
    assert d["cycles"][0] == dict(loop=big + [big[0]], size=10, pairs=45)
    assert [x["loop"][0] for x in d["cycles"][1:]] == paths[:14:2]
    assert len(d["edges"]) == 40 and all(e["source"] not in big for e in d["edges"])
