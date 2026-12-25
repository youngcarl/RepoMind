"""Behavior assertions can only cite contiguous source, never synthetic answers."""

import pytest
from repomind.behavior_evidence import extract

SUBJECT = "pkg/rates.py"
SOURCE = '''\
def normalize_rate(value, digits=2):
    """Use two decimals by default.
    Returns the rounded rate, or None for a missing value.
    Raises ValueError on negative rates.

    >>> normalize_rate(2.123)
    2.12
    >>> normalize_rate(
    ...     None)
    None
    """
    if value is None:
        return None
    if value < 0:
        raise ValueError("negative rate")
    return round(value,digits)
'''
CLIENT = """\
from .rates import normalize_rate as adjust

def total(values):
    return sum(adjust(value) for value in values)
"""


def pick(source=SOURCE, prompt="normalize_rate", **kwargs):
    return extract({SUBJECT: source}, prompt, [SUBJECT], [SUBJECT], **kwargs)


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_citations_are_reproducible_and_bounded(newline):
    files = {SUBJECT: SOURCE.replace("\n", newline), "pkg/bill.py": CLIENT}
    results = extract(
        files, "Focus: normalize_rate\nPreserve negative value behavior", [SUBJECT], list(files)
    )
    assert len(results) == 6
    assert results[0]["kind"] == "example"
    assert {r["kind"] for r in results} == {"example", "contract", "guard", "consumer"}
    assert any("adjust(value)" in r["snippet"] for r in results if r["kind"] == "consumer")
    assert any("...     None)" in r["snippet"] for r in results)
    for r in results:
        assert set(r) == {"kind", "path", "start", "end", "snippet"}
        assert 0 < len(r["snippet"]) <= 720
        lines = files[r["path"]].splitlines(keepends=True)
        assert "".join(lines[r["start"] - 1 : r["end"]]).rstrip("\r\n") == r["snippet"]


def test_default_from_signature_and_guard():
    source = "def parse_host(text, *, default=None):\n    if not text:\n        return default\n    return text\n"
    result = pick(source, "parse_host")
    assert {r["kind"] for r in result} == {"contract", "guard"}
    assert any(r["snippet"] == "    if not text:\n        return default" for r in result)


def test_exact_defaults_and_doc_contract():
    source = '''def pricing(kind="usd"):
    """Raises:
        LookupError: unknown currency.
    """
    pass
'''
    result = pick(source, "pricing")
    assert any('kind="usd"' in r["snippet"] for r in result)
    assert any("LookupError" in r["snippet"] for r in result)


@pytest.mark.parametrize(
    "path",
    [
        "tests/subject.py",
        "pkg/test_rates.py",
        "pkg/tests_rates.py",
        "pkg/conftest.py",
        "pkg/setup.py",
        "spec/rates.py",
        "pkg/spec_rates.py",
        "pkg/test.py",
        "pkg/rates_test.py",
        "pkg/rates_tests.py",
        ".local/rates.py",
        "pkg/credentials.py",
        "pkg/fixture_gen.py",
        "docs/rates.py",
        "fixtures/rates.py",
        "examples/rates.py",
        "../escape.py",
        "pkg/readme.md",
        "pkg/sample.pyc",
        "pkg/rates.js",
    ],
)
def test_only_implementation(path):
    assert extract({path: SOURCE}, "normalize_rate", [path], [path]) == []


@pytest.mark.parametrize(
    "source",
    [
        "def normalize_rate(:",
        "def normalize_rate(value):\n    pass",
        "# >>> normalize_rate(10)\n# False",
        "x = '>>> normalize_rate(10)'",
        SOURCE + "\npassword='example_only'\n",
        SOURCE + "\n#\u202e",
        'def normalize_rate(x):\n    """\\n>>> normalize_rate(x)\\n"""\n    pass',
        'def normalize_rate(x):\n    """\n    >>> normalize_rate(1)\n    """\n    pass',
        "x=" + ("(" * 160) + "1" + (")" * 160),
    ],
)
def test_abstain(source):
    assert not pick(source)


def test_no_code_execution(tmp_path):
    path = tmp_path / "executed"
    source = f"from pathlib import Path\nPath({str(path)!r}).touch()\n" + SOURCE
    assert pick(source)
    assert not path.exists()


def test_reject_unrelated_files_and_boilerplate():
    assert not pick(
        prompt="Adjust timestamps\nEdit ONE implementation file only. Preserve normalize_rate"
    )
    assert not pick(prompt="")
    assert not pick(prompt="the and with")
    assert extract({SUBJECT: SOURCE}, "normalize_rate", [SUBJECT], []) == []
    assert extract({}, "normalize_rate", [SUBJECT], [SUBJECT]) == []


@pytest.mark.parametrize("limit", [0, -1, False, 1, 2, 4])
def test_limits(limit):
    assert len(pick(limit=limit)) == max(0, limit)


def test_avoid_partial_long_or_wrapped_answer():
    source = (
        'def normalize_rate(x):\n    """\n    >>> normalize_rate(1)\n    '
        + ("2" * 721)
        + '\n    """\n    return x'
    )
    assert not pick(source)


def test_scope_and_determinism():
    files = {SUBJECT: SOURCE, "other.py": SOURCE, "pkg/bill.py": CLIENT, "sensitive.py": SOURCE}
    inventory = ["other.py", SUBJECT, "pkg/bill.py", SUBJECT]
    left = extract(files, "normalize_rate", [SUBJECT], inventory)
    right = extract(dict(reversed(files.items())), "normalize_rate", [SUBJECT], inventory[::-1])
    assert left == right and left[0]["path"] == SUBJECT
    assert len(set(r["snippet"] for r in left)) == len(left)
    assert "sensitive.py" not in {r["path"] for r in left}


def test_prefer_example_over_default():
    assert pick(limit=1)[0]["kind"] == "example"
    assert "2.12" in pick(limit=1)[0]["snippet"]


def test_unrelated_import_alias_is_not_a_witness():
    files = {
        SUBJECT: SOURCE,
        "peer.py": "from unrelated import normalize_rate as norm\nbill = norm(12)\n",
    }
    assert {e["path"] for e in extract(files, "normalize_rate", [SUBJECT], list(files))} == {
        SUBJECT
    }


def test_discard_embedded_tests():
    source = "class TestCalculation:\n    def normalize_rate(self, x=1):\n        assert x\n"
    assert pick(source) == []


def test_class_doc_mentions_target():
    source = '''class Parser:
    """
    >>> Parser().parse_item("x")
    "x"
    """
    def parse_item(self,x):
        return x
'''
    assert pick(source, "parse_item")[0]["kind"] == "example"


def test_sensitive_prompt_never_seeds_a_query():
    assert not pick(prompt="normalize_rate password='mock fixture'")
