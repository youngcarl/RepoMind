"""The offline retrieval report keeps the original predictions and benchmark boundaries."""

import base64
import copy
import hashlib
import html
import json
import re
from html.parser import HTMLParser

import pytest

from scripts.ranking_report import render


def _run(paths):
    gold = {"a.py", "b.py"}
    rank = next((i for i, path in enumerate(paths, 1) if path in gold), None)
    return {
        "retrieved": paths,
        "hit@1": int(rank == 1),
        "recall@3": len(gold.intersection(paths[:3])) / len(gold),
        "rr@8": 1 / rank if rank else 0,
    }


def _case(question, body, lexical, full):
    return {
        "project": "synthetic",
        "query": question,
        "targets": ["a.py", "b.py"],
        "runs": {"full": _run(full), "lexical": _run(lexical), "body": _run(body)},
    }


def _data():
    both = ["a.py", "b.py"]
    later = ["x.py", "a.py", "b.py"]
    partial = ["a.py", "x.py", "y.py", "b.py"]
    absent = ["x.py"]
    return {
        "suites": [
            {
                "name": "challenge",
                "queries": 1,
                "projects": 1,
                "metrics": {
                    "body": {"hit@1": 1, "recall@3": 1, "mrr@8": 1},
                    "lexical": {"hit@1": 0, "recall@3": 0, "mrr@8": 0},
                    "full": {"hit@1": 0, "recall@3": 0, "mrr@8": 0},
                },
                "cases": [_case("退化样本", both, absent, [])],
            },
            {
                "name": "v1",
                "queries": 4,
                "projects": 1,
                "metrics": {
                    "body": {"hit@1": 0.25, "recall@3": 0.375, "mrr@8": 0.375},
                    "lexical": {"hit@1": 0.25, "recall@3": 0.75, "mrr@8": 0.5},
                    "full": {"hit@1": 0.5, "recall@3": 0.625, "mrr@8": 0.625},
                },
                "cases": [
                    _case("首次命中后移", [], both, later),
                    _case("首次命中前移", partial, later, both),
                    _case("均未命中", absent, absent, absent),
                    _case("首位命中但少覆盖一个文件", later, later, partial),
                ],
            },
        ]
    }


def test_two_separate_benchmarks_with_signed_ablation_deltas():
    source = _data()
    original = copy.deepcopy(source)
    page = render(source)
    assert source == original
    source["suites"].reverse()
    assert render(json.loads(json.dumps(source, sort_keys=True))) == page
    assert "<h1>检索消融对照</h1>" in page
    assert "不代表线上精度" in page and "前 20 个检索片段" in page and "前 8 个文件" in page
    assert "一跳依赖图" in page and "前四文件多样化" in page
    frozen, challenge = page.split('<section id="v1">')[1].split('<section id="challenge">')
    assert "4 道问题" in frozen and "1 道问题" in challenge
    assert "退化样本" not in frozen and "首次命中后移" not in challenge
    assert "62.50%" in frozen and "62.50%" not in challenge
    assert "+37.50 pp" in frozen and "-12.50 pp" in frozen and "+25.00 pp" in frozen
    assert "+0.125" in frozen and "+0.250" in frozen and "+0.250 pp" not in frozen
    assert "-100.00 pp" in challenge and "-1.000" in challenge
    assert frozen.count("<meter ") == challenge.count("<meter ") == 9


def test_case_changes_track_rank_and_coverage_independently():
    page = render(_data())
    summary = page.split('<div class="change-summary">')[1].split('<div class="cases">')[0]
    rows = re.findall(r'<div class="comparison">(.*?)</div></div>', summary)
    # Counts are improvements, regressions, tradeoffs, ties, in that order.
    assert [re.findall(r"<b>(\d+)</b>", row) for row in rows] == [
        ["1", "0", "1", "2"],
        ["1", "1", "1", "1"],
        ["2", "0", "1", "1"],
    ]
    questions = re.findall(r'<details class="case">(.*?)</details>', page)
    assert len(questions) == 5
    assert all(q.count('class="ranking ') == 3 for q in questions)
    assert "依赖图 · 退化" in questions[0] and "整体 · 提升" in questions[0]
    assert "词项 · 取舍" in questions[1] and "依赖图 · 提升" in questions[1]
    assert "整体 · 持平" in questions[2] and 'class="hit"' not in questions[2]
    assert "依赖图 · 取舍" in questions[3] and "整体 · 取舍" in questions[3]
    assert "整体 · 退化" in questions[4] and "未检索到文件" in questions[4]
    full = questions[3].split('class="ranking full"')[1]
    assert re.findall(r"<code>(.*?)</code>", full) == ["a.py", "x.py", "y.py", "b.py"]
    assert full.count('class="hit"') == 2
    assert "<dd>50.00%</dd>" in full and "<dd>1.000</dd>" in full


class ClosedPage(HTMLParser):
    def handle_starttag(self, tag, attrs):
        assert tag not in {"script", "iframe", "img", "svg", "form", "link", "object", "embed"}
        for name, value in attrs:
            assert not name.startswith("on") and name not in {"src", "style", "srcset", "action"}
            if name == "href":
                assert tag == "a" and value in {"#top", "#v1", "#challenge", "#methodology"}


def test_untrusted_fields_are_text_only_and_csp_pins_the_inline_stylesheet():
    data = _data()
    injection = """</summary><img src="x" onerror='alert(1)'>&<script>bad()</script>"""
    case = data["suites"][0]["cases"][0]
    case.update(query=injection, project=injection, targets=[injection])
    case["runs"]["full"]["retrieved"] = [injection, "part\u202eevil.py"]
    data["suites"][0]["metrics"]["secret"] = "not-a-report-field"
    data["source"] = "not-a-report-field"
    page = render(data)
    parser = ClosedPage()
    parser.feed(page)
    parser.close()
    assert page.count(html.escape(injection)) == 4 and injection not in page
    assert "\u202e" not in page and "not-a-report-field" not in page
    (css,) = re.findall(r"<style>(.*?)</style>", page, re.S)
    css_hash = base64.b64encode(hashlib.sha256(css.encode()).digest()).decode()
    assert 'http-equiv="Content-Security-Policy"' in page
    assert "default-src 'none'" in page and "script-src 'none'" in page
    assert f"style-src 'sha256-{css_hash}'" in page and "'unsafe-inline'" not in page
    assert "@import" not in css and "url(" not in css


@pytest.mark.parametrize("value", [float("nan"), float("inf"), 1.2, -0.5, True, "0.1"])
def test_malformed_scores_fail_instead_of_becoming_html_or_false_results(value):
    source = _data()
    source["suites"][1]["metrics"]["body"]["recall@3"] = value
    with pytest.raises(ValueError):
        render(source)
    source = _data()
    source["suites"][0]["cases"][0]["runs"]["lexical"]["rr@8"] = value
    with pytest.raises(ValueError):
        render(source)


def test_suite_identity_and_counts_are_not_freeform_html():
    source = _data()
    for field, bad in [("name", "v1"), ("name", "<svg>"), ("projects", "1"), ("queries", 16)]:
        bad_data = copy.deepcopy(source)
        bad_data["suites"][0][field] = bad
        with pytest.raises(ValueError):
            render(bad_data)
