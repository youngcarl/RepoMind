"""Safety and ranking invariants for the large Python archive adapter."""

import io
import stat
import zipfile

import pytest
from repomind import indexer, large_repo


def archive(entries):
    r = io.BytesIO()
    with zipfile.ZipFile(r, "w") as z:
        for k, v in entries:
            z.writestr(k, v)
    return r


def test_project_snapshot_can_exceed_the_upload_entry_count():
    rows = [(f"rev/assets/file{i}.txt", "abc") for i in range(4100)]
    rows.extend(
        [
            ("rev/pkg/helpers.py", "def actual_target():\n    return 7\n"),
            ("rev/tests/test_example.py", "from pkg.helpers import actual_target\n"),
        ]
    )
    src = archive(rows)
    with pytest.raises(ValueError):
        indexer.ingest(src.getvalue())
    data, files, stats = large_repo.select(src, "incorrect actual_target()", limit=1)
    assert sorted(files) == ["pkg/helpers.py"] and stats["entries"] == 4102
    assert indexer.ingest(data) == files


def test_ambiguous_names_fail_closed():
    with pytest.raises(ValueError, match="ambiguous"):
        large_repo.select(archive([("r/main.py", "needle"), ("r/MAIN.py", "needle")]), "needle")


def test_ignore_unsafe_and_sensitive_inputs():
    symlink = zipfile.ZipInfo("rev/symlink.py")
    symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
    rows = [
        ("rev/code.py", "result = 'needle'\n"),
        (symlink, "needle"),
        ("rev/../dirty.py", "needle"),
        ("rev/credentials.py", "needle"),
        ("rev/passwords.py", "needle"),
        ("rev/data.py", 'password="example-needle"'),
        ("rev/notcode.json", "needle"),
    ]
    assert set(large_repo.select(archive(rows), "needle")[1]) == {"code.py"}


def test_standalone_comment_redacted_without_line_drift():
    src = '# some_token="with spaces"\n\ndef slugify():\n    return 1\n'
    assert indexer.is_sensitive(src)
    package, files, stats = large_repo.select(archive([("r/code.py", src)]), "slugify")
    assert stats["masked_files"] == ["code.py"]
    assert files["code.py"].splitlines()[2] == "def slugify():"
    assert not indexer.is_sensitive(files["code.py"])
    with zipfile.ZipFile(io.BytesIO(package)) as z:
        assert b"some_token" not in z.read("checkout/code.py")


@pytest.mark.parametrize(
    "snippet",
    [
        'password = "secret-value"',
        'x = 1 # password="private"',
        '"""\n# password="private"\n"""',
        '# token="example"\npassword="sensitive"\n',
    ],
)
def test_non_comment_assignments_never_reach_the_model(snippet):
    assert large_repo.mask_comments(snippet) is None


@pytest.mark.parametrize(
    "kwargs", [dict(limit=0), dict(limit=301), dict(budget=0), dict(budget=2**22)]
)
def test_cannot_override_existing_upload_limits(kwargs):
    with pytest.raises(ValueError):
        large_repo.select(archive([("r/test.py", "needle")]), "needle", **kwargs)


def test_eligibility_is_not_a_source_code_rewrite():
    a = "def value():\n    return 3\n"
    assert large_repo.mask_comments(a) == a
    _, files, _ = large_repo.select(archive([("r/test.py", a)]), "value")
    assert files["test.py"] == a


def test_empty_query_rejected():
    with pytest.raises(ValueError):
        large_repo.select(archive([("r/test.py", "data")]), "the and")
