"""The integration bundle never stitches together different runs or product test scopes."""

import difflib

import pytest

from scripts import oss_delivery as delivery
from scripts import oss_sandbox as box


def fixture():
    rows = [
        dict(
            id=c["id"],
            project=c["project"],
            ok=True,
            model="gpt-5.4",
            mode="openai",
            task=f"new-{i}",
        )
        for i, c in enumerate(box.CASES)
    ]
    return dict(results=rows, delivery_rate=1)


@pytest.mark.parametrize("invalid", ["task", "mode", "model", "incomplete", "outage"])
def test_only_remote_complete_trial_can_integrate(invalid):
    data = fixture()
    first = data["results"][0]
    if invalid == "task":
        first["task"] = data["results"][-1]["task"]
    elif invalid == "mode":
        first["mode"] = "external"
    elif invalid == "model":
        first["model"] = "gpt-4.1-mini"
    elif invalid == "incomplete":
        data["results"].pop()
    else:
        data["delivery_rate"] = None
    with pytest.raises(RuntimeError, match="not_single"):
        delivery.admitted(data)


def test_skip_whole_repository_on_one_failed_candidate():
    data = fixture()
    data["results"][0]["ok"] = False
    data["delivery_rate"] = 5 / 6
    assert delivery.admitted(data) == ["python/cpython", "pytest-dev/pytest"]


def test_sandbox_project_and_individual_scope_do_not_mix(monkeypatch):
    case = box.CASES[0]
    two = {c["target"]: "text" for c in box.CASES if c["project"] == case["project"]}
    assert len(two) == 2
    monkeypatch.setattr(box, "_test_checkout", lambda c, overlay: (c, overlay))
    with pytest.raises(RuntimeError, match="invalid_overlay"):
        box.test(case, two)
    with pytest.raises(RuntimeError, match="project_scope"):
        box.test_combined(case, dict(two, other="another file"))
    assert box.test_combined(case, two) == (case, two)


def diff(path, a, b):
    return "".join(
        difflib.unified_diff(
            a.splitlines(keepends=True),
            b.splitlines(keepends=True),
            fromfile="a/" + path,
            tofile="b/" + path,
        )
    )


def test_same_file_changes_must_apply_in_both_orders(tmp_path, monkeypatch):
    monkeypatch.setattr(box, "CACHE", tmp_path)
    p = "src/demo.py"
    original = "".join(f"x{i} = {i}\n" for i in range(20))
    first = original.replace("x1 = 1\n", "x1 = 5\n")
    last = original.replace("x18 = 18\n", "x18 = 44\n")
    edits = [(p, diff(p, original, first)), (p, diff(p, original, last))]
    head, patch = delivery.combine({p: original}, edits)
    assert "x1 = 5\n" in head[p] and "x18 = 44\n" in head[p]
    assert box.apply({p: original}, patch, [p]) == head
    with pytest.raises(RuntimeError, match="git_apply"):
        delivery.combine({p: original}, [edits[0], edits[0]])
