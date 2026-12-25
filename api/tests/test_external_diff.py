import hashlib
from dataclasses import FrozenInstanceError

import pytest
from repomind import materialize
from repomind.external_diff import normalize

BASE = {"calc.py": "x = 1\n", "keep.md": "Keep\n"}
PATCH = "--- a/calc.py\n+++ b/calc.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"


def test_normalize_returns_independent_replayable_result():
    result = normalize(BASE, PATCH)
    assert result.paths == ["calc.py"]
    assert result.updated == {**BASE, "calc.py": "x = 2\n"}
    assert materialize.apply_patch(BASE, result.patch) == result.updated
    with pytest.raises(FrozenInstanceError):
        result.patch = ""
    result.updated.clear()
    assert BASE == {"calc.py": "x = 1\n", "keep.md": "Keep\n"}


@pytest.mark.parametrize(
    "raw",
    [
        None,
        b"raw",
        "",
        PATCH.rstrip(),
        PATCH + "\n",
        "界" * 22000 + "\n",
        PATCH + "\udc80",
        PATCH.replace("1\n+", "\x00\n+"),
        PATCH.replace("calc.py", "../calc.py"),
        PATCH.replace("x = 1", "private_input"),
        PATCH.replace("x = 2", "token = 'private_input'"),
        PATCH.replace("calc.py", "absent.py"),
    ],
)
def test_untrusted_input_refused_without_echo(raw):
    with pytest.raises(ValueError) as exc:
        normalize(BASE, raw)
    assert "private_input" not in str(exc.value)


def test_zero_context_multiple_hunks_reemitted_from_snapshot():
    files = {"a.py": "a\nb\nc\nd\ne\n"}
    raw = "--- a/a.py\n+++ b/a.py\n@@ -0,0 +1 @@\n+first\n@@ -4,1 +5,1 @@\n-d\n+D\n"
    result = normalize(files, raw)
    assert result.patch != raw
    assert result.updated == {"a.py": "first\na\nb\nc\nD\ne\n"}
    assert materialize.apply_patch(files, result.patch) == result.updated
    assert normalize(files, result.patch) == result


@pytest.mark.parametrize(
    "hunks",
    [
        "@@ -1 +2 @@\n-a\n+A\n",
        "@@ -3 +3 @@\n-b\n+B\n",
        "@@ -1,2 +1 @@\n-a\n+A\n",
        "@@ -1 +1 @@\n-a\n+A\n@@ -1 +1 @@\n-a\n+A\n",
        "@@ -4 +4 @@\n-b\n+B\n",
        "@@ -3 +3 @@\n-c\n+C\n@@ -1 +1 @@\n-a\n+A\n",
    ],
)
def test_never_fuzz_or_seek_for_context(hunks):
    with pytest.raises(ValueError):
        normalize({"a.py": "a\nb\nc\n"}, "--- a/a.py\n+++ b/a.py\n" + hunks)


def test_context_header_labels_removed_but_header_like_payload_survives():
    raw = PATCH.replace("@@\n", "@@ def 数据() -> None: @@ ignored\n").replace(
        "x = 2", "@@ -1 +1 @@ payload"
    )
    result = normalize(BASE, raw)
    assert result.updated["calc.py"] == "@@ -1 +1 @@ payload\n"
    assert "ignored" not in result.patch
    assert "@@ -1 +1 @@ payload" in result.patch


@pytest.mark.parametrize("suffix", ["@@@ merged", "@@hidden", "@@\tlabel", "@ @@", "@@ \u202e"])
def test_reject_combined_diff_and_malformed_section_labels(suffix):
    with pytest.raises(ValueError):
        normalize(BASE, PATCH.replace("@@\n", suffix + "\n"))


def oid(text, algorithm="sha1"):
    data = text.encode()
    return hashlib.new(
        algorithm, b"blob %d\0" % len(data) + data, usedforsecurity=False
    ).hexdigest()


GIT = "diff --git a/calc.py b/calc.py\n"


@pytest.mark.parametrize("algorithm", ["sha1", "sha256"])
@pytest.mark.parametrize("width", [4, 7, 64])
def test_verify_git_index_prefixes_in_same_object_format(algorithm, width):
    before = oid(BASE["calc.py"], algorithm)[:width]
    after = oid("x = 2\n", algorithm)[:width]
    raw = GIT + f"index {before}..{after} 100644\n" + PATCH
    assert normalize(BASE, raw) == normalize(BASE, PATCH)
    with pytest.raises(ValueError, match="索引"):
        normalize(BASE, raw.replace("x = 2", "x = 3"))


@pytest.mark.parametrize(
    "header",
    [
        "diff --git a/other.py b/calc.py\n",
        GIT + "index 0..abcd\n",
        GIT + "index aaaaa..bbbbb 100664\n",
        GIT + "index abcd..ef01 100755\n",
        GIT + "old mode 100644\nnew mode 100755\n",
        GIT + "similarity index 99%\n",
        GIT + "Binary files a/calc.py and b/calc.py differ\n",
        GIT + f"index {oid('different')}..{oid('changed')}\n",
    ],
)
def test_git_metadata_mismatch_cannot_be_ignored(header):
    with pytest.raises(ValueError):
        normalize(BASE, header + PATCH)


OTHER = "--- a/keep.md\n+++ b/keep.md\n@@ -1 +1 @@\n-Keep\n+diff --git a/other b/other\n"
GIT_OTHER = "diff --git a/keep.md b/keep.md\n"


def test_multifile_import_reorders_deterministically():
    result = normalize(BASE, GIT_OTHER + OTHER + GIT + PATCH)
    assert result == normalize(BASE, PATCH + OTHER)
    assert result.paths == ["calc.py", "keep.md"]
    assert result.updated["keep.md"] == "diff --git a/other b/other\n"
    assert materialize.apply_patch(BASE, result.patch) == result.updated


@pytest.mark.parametrize(
    "raw",
    [
        GIT + PATCH + OTHER,
        PATCH + GIT_OTHER + OTHER,
        (GIT + PATCH) * 2,
        (GIT + PATCH) * 5,
        GIT + PATCH + GIT_OTHER,
        GIT + PATCH + GIT_OTHER + OTHER.replace("-Keep", "-Stale"),
    ],
)
def test_reject_mixed_or_partial_batches_atomically(raw):
    original = BASE.copy()
    with pytest.raises(ValueError):
        normalize(original, raw)
    assert original == BASE


@pytest.mark.parametrize("raw", [PATCH, GIT + PATCH + GIT_OTHER + OTHER])
def test_windows_transport_preserves_actual_content(raw):
    assert normalize(BASE, raw.replace("\n", "\r\n")) == normalize(BASE, raw)


@pytest.mark.parametrize(
    "raw",
    [
        PATCH.replace("\n", "\r\n", 1),
        PATCH.replace("\n", "\r\r\n"),
        PATCH.replace("\n", "\r"),
        PATCH.replace("1\n+", "1\r\n+"),
        PATCH.replace("@@\n", "@@ " + "a" * (65536 - len(PATCH) - 1) + "\n").replace("\n", "\r\n"),
    ],
)
def test_transport_never_silently_repairs_or_shrinks_to_fit(raw):
    with pytest.raises(ValueError):
        normalize(BASE, raw)


def quoted(token):
    suffix = "\t" if " " in token else ""
    return (
        f'diff --git "a/{token}" "b/{token}"\n'
        f'--- "a/{token}"{suffix}\n+++ "b/{token}"{suffix}\n'
        "@@ -1 +1 @@\n-before\n+after\n"
    )


@pytest.mark.parametrize("name", ["计算.py", "计算 box.py", "目录/名前.ts", "日本/읽기.md"])
def test_git_default_utf8_quoting_including_spaces(name):
    token = "".join(chr(b) if b < 128 else "\\%03o" % b for b in name.encode())
    files = {name: "before\n"}
    raw = quoted(token)
    result = normalize(files, raw)
    assert result.paths == [name]
    assert materialize.apply_patch(files, result.patch) == {name: "after\n"}
    with pytest.raises(ValueError):
        normalize(files, raw.replace("b/", "b/alt/", 1))


@pytest.mark.parametrize(
    "token",
    [
        r"\377.py",
        r"\302\200.py",
        r"\142ase.py",
        r"\002.py",
        r"\n.py",
        r"\100",
        r"\300\257.py",
        r"\341z.py",
        r"\344\270\255\057base.py",
        "中.py",
    ],
)
def test_quote_handling_rejects_invalid_octets_and_obscured_ascii(token):
    with pytest.raises(ValueError):
        normalize({"base.py": "before\n", "中.py": "before\n"}, quoted(token))


@pytest.mark.parametrize("name", ["calc.py", "a/calc.py", "b/calc.py", "calc launch.py", "计算.py"])
def test_no_prefix_requires_literal_name_and_never_strips_folders(name):
    if name.isascii():
        old, new = BASE["calc.py"], "x = 2\n"
        label = name + ("\t" if " " in name else "")
        raw = f"diff --git {name} {name}\n--- {label}\n+++ {label}\n" + PATCH.split("\n", 2)[2]
    else:
        old, new = "before\n", "after\n"
        raw = quoted(r"\350\256\241\347\256\227.py").replace("a/", "").replace("b/", "")
    files = {**BASE, name: old}
    result = normalize(files, raw)
    assert result.paths == [name]
    assert result.updated == {**files, name: new}
    with pytest.raises(ValueError):
        normalize(files, raw.replace("diff --git ", "diff --git stray/", 1))


def test_unframed_no_prefix_would_be_ambiguous():
    with pytest.raises(ValueError):
        normalize(BASE, PATCH.replace("a/", "").replace("b/", ""))


@pytest.mark.parametrize(
    "label", ["界" * 683, "password = 'private_input'", "Bearer private_input"]
)
def test_discarded_function_metadata_still_screened(label):
    raw = PATCH.replace("@@\n", "@@ " + label + "\n")
    with pytest.raises(ValueError, match="标题") as exc:
        normalize(BASE, raw)
    assert "private_input" not in str(exc.value)


def test_exact_section_bytes_boundary():
    assert normalize(BASE, PATCH.replace("@@\n", "@@ " + "a" * 2047 + "\n")).patch == PATCH


def test_zero_context_chunk_limit_before_diff_work(monkeypatch):
    from repomind import sandbox

    def unexpected(*args):
        raise AssertionError("over-budget input reached diff generation")

    monkeypatch.setattr(sandbox, "_patch", unexpected)
    raw = "--- a/calc.py\n+++ b/calc.py\n" + "".join(
        f"@@ -{n} +{n} @@\n-x\n+y\n" for n in range(1, 1026)
    )
    with pytest.raises(ValueError, match="数量"):
        normalize({"calc.py": "x\n" * 1025}, raw)
