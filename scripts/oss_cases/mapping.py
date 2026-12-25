"""Independent regression for pytest-dev/pytest #13815. Run from the checkout root."""

import sys
from itertools import permutations
from pathlib import Path

sys.path.insert(0, str(Path.cwd() / "src"))
from _pytest import python_api as api

assert Path(api.__file__).resolve() == (Path.cwd() / "src/_pytest/python_api.py").resolve()

expected = {"stable": 1.0, "bad": 8.0, "other": 32.0}
actual = {**expected, "bad": 10.0}
probe = api.approx(expected)
for order in permutations(expected):
    reordered = {k: actual[k] for k in order}
    assert probe != reordered
    assert probe == {k: expected[k] for k in order}
    lines = probe._repr_compare(reordered)
    assert "Mismatched elements: 1 / 3:" in lines[0], lines
    assert lines[1] == "Max absolute difference: 2.0", lines
    assert lines[2] == "Max relative difference: 0.25", lines
    assert len(lines) == 5 and lines[4].split()[:5] == ["bad", "|", "10.0", "|", "8.0"], lines
# More than one mismatch and non-string keys.
p = api.approx({1: 2.0, 2: 8.0, 3: 5.0})
report = p._repr_compare({2: 10.0, 3: 5.0, 1: 3.0})
assert "Mismatched elements: 2 / 3:" in report[0] and len(report) == 6, report
assert {row.split()[0] for row in report[4:]} == {"1", "2"}
print("PASS pytest/13815")
