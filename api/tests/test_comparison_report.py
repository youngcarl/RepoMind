"""Tests for deterministic, portable comparison reports and inert review views."""

import copy
import html
import io
import json
import zipfile
from html.parser import HTMLParser
from types import SimpleNamespace

import pytest
from repomind.comparison import compare
from repomind.comparison_report import pack
from repomind.indexer import build_index


def snapshot(files, label):
    return SimpleNamespace(
        name=f"商城 · {label}",
        id=f"id-{label}",
        revision=label * 64,
        files=files,
        graph=build_index(files),
    )


@pytest.fixture
def report():
    base = {
        "shop/__init__.py": "",
        "shop/pricing.py": "from shop.rates import RATE\nprice = RATE  # SOURCE_MARKER\n",
        "shop/rates.py": "RATE = 1\n",
        "shop/checkout.py": "from shop.pricing import price\n",
        "shop/legacy.py": "def legacy(): pass\n",
        "docs/old.md": "REMOVED_MARKER\n",
        "tests/test_checkout.py": "from shop.checkout import price\n",
    }
    head = {
        **base,
        "shop/pricing.py": "from shop.rates import RATE\nprice = RATE * 2\n",
        "tests/test_pricing.py": "from shop.pricing import price\n",
    }
    head["shop/legacy_rates.py"] = head.pop("shop/legacy.py")
    del head["docs/old.md"]
    return compare(snapshot(base, "a"), snapshot(head, "b"))


def read(blob):
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        assert z.namelist() == ["REPORT.html", "REPORT.md", "comparison.json"]
        assert z.testzip() is None
        assert all(info.date_time == (1980, 1, 1, 0, 0, 0) for info in z.infolist())
        return tuple(z.read(name).decode("utf-8") for name in z.namelist())


def test_offline_report_round_trip_with_real_comparison(report):
    original = copy.deepcopy(report)
    blob = pack(report)
    assert report == original
    assert pack(json.loads(json.dumps(report, sort_keys=True))) == blob
    page, markdown, metadata = read(blob)
    assert json.loads(metadata) == report
    for text in (page, markdown, metadata):
        assert "商城 · a" in text and "商城 · b" in text
        assert "SOURCE_MARKER" not in text and "REMOVED_MARKER" not in text
        assert "shop/legacy.py" in text and "shop/legacy_rates.py" in text
        assert "tests/test_checkout.py" in text and "tests/test_pricing.py" in text
    for view in (page, markdown):
        assert "tests/test_checkout.py → shop/checkout.py → shop/pricing.py" in view
        assert "未覆盖导入解析" in view
        assert "静态导入分析" in view
        assert "不代表覆盖率或测试已执行" in view
        assert all(label in view for label in ("修改", "删除", "新增", "重命名", "未变"))
    assert "两侧推荐：`tests/test_checkout.py`" in markdown
    assert "目标推荐：`tests/test_pricing.py`" in markdown
    assert "shop/pricing.py → shop/rates.py" in page
    assert "| 重命名 | `shop/legacy.py` → `shop/legacy_rates.py` | 1 | 1 |" in markdown


@pytest.mark.parametrize(
    ("left", "right", "phrase"),
    [
        ({"same.py": "x=1"}, {"same.py": "x=1"}, "两个快照中的已索引文件相同"),
        ({"same.py": "x=1"}, {"same.py": "x=1", "empty.py": ""}, "| 新增 | `empty.py` | — | 0 |"),
        ({"same.py": "x=1", "empty.py": ""}, {"same.py": "x=1"}, "| 删除 | `empty.py` | 0 | — |"),
    ],
)
def test_one_sided_and_identical(left, right, phrase):
    result = compare(snapshot(left, "a"), snapshot(right, "b"))
    page, markdown, metadata = read(pack(result))
    assert json.loads(metadata) == result
    assert phrase in markdown
    assert "未定位到候选测试" in markdown and "未定位到候选测试" in page
    assert page.count("此侧没有变更文件") == (2 if left == right else 1)


def test_renamed_tests_are_scoped_to_their_recommending_snapshots():
    result = compare(
        snapshot({"tests/test_old.py": "assert True"}, "a"),
        snapshot({"tests/test_new.py": "assert True"}, "b"),
    )
    page, markdown, _ = read(pack(result))
    assert "基线推荐：`tests/test_old.py`" in markdown
    assert "目标推荐：`tests/test_new.py`" in markdown
    assert "<small>基线</small><code>tests/test_old.py</code>" in page
    assert "<small>目标</small><code>tests/test_new.py</code>" in page


class PageInspector(HTMLParser):
    """Compare tags and attributes before and after injecting hostile field values."""

    def __init__(self, page):
        super().__init__()
        self.nodes = []
        self.feed(page)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.nodes.append((tag, attrs))

    def handle_endtag(self, tag):
        self.nodes.append(("/" + tag, []))


def test_malicious_strings_cannot_change_markup_or_initiate_requests(report):
    clean = PageInspector(read(pack(report))[0])
    payload = (
        """</style><script>alert('x')</script><img src="//example.invalid" onerror="boom">&"""
        + "`|\n# injected\u202e"
    )
    report["base"].update(name=payload, revision=payload, id=payload)
    report["head"]["name"] = payload
    for change in report["changes"]:
        change["path"] = payload
        if change["old_path"] is not None:
            change["old_path"] = payload
    report["tests"] = [payload] * len(report["tests"])
    report["before"]["unsupported"] = [payload]
    report["before"]["affected"][0]["chain"][0] = payload
    report["before"]["dependencies"][0]["target"] = payload
    page, markdown, metadata = read(pack(report))
    assert json.loads(metadata) == report
    assert html.escape(payload.split("`")[0]) in page
    assert PageInspector(page).nodes == clean.nodes
    for tag, attrs in clean.nodes:
        assert tag not in {"script", "link", "a", "img", "svg", "iframe", "object", "form"}
        assert all(
            key not in {"href", "src", "srcset", "action"} and not key.startswith("on")
            for key, _ in attrs
        )
    assert "default-src 'none'" in page and "url(" not in page
    for text in (page, markdown):
        assert "<script>" not in text and "<img " not in text
        assert "\n# injected" not in text and "\u202e" not in text
    assert "\\u0060\\u007c\\u000a" in markdown


def test_truncated_witnesses_remain_complete_in_metadata(report):
    rows = [
        dict(
            path=f"root{i}.py",
            distance=7,
            chain=[f"step{i}_{n}.py" for n in range(8)],
            is_test=False,
        )
        for i in range(12)
    ]
    report["before"]["affected"] = rows
    page, markdown, metadata = read(pack(report))
    assert json.loads(metadata)["before"]["affected"] == rows
    for text in (page, markdown):
        assert "step0_0.py → step0_1.py → … → step0_6.py → step0_7.py" in text
        assert "step11_0.py" not in text
        assert "comparison.json" in text


@pytest.mark.parametrize(
    ("parent", "key", "value"),
    [
        ((), "diff", "+secret"),
        (("base",), "files", {"secret.txt": "..."}),
        (("changes", 0), "content", "blob"),
        (("before", "affected", 0), "source", "blob"),
        (("before", "dependencies", 0), "target", {"source": "blob"}),
        (("changes", 0), "kind", 'added" onclick="boom'),
        (("changes", 0), "new_lines", "<script>"),
        (("counts",), "added", False),
        (("counts",), "modified", 90),
    ],
)
def test_unexpected_payload_fields_or_unsafe_markup_attributes_are_rejected(
    report, parent, key, value
):
    target = report
    for part in parent:
        target = target[part]
    target[key] = value
    with pytest.raises(ValueError):
        pack(report)
