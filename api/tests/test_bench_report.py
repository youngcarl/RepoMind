"""Shape, semantics and output-encoding tests for the offline acceptance report."""

from __future__ import annotations

import base64
import hashlib
import re
from copy import deepcopy
from html.parser import HTMLParser

import pytest

from scripts.agentbench.report import render


def fixture(*, docker: bool = True) -> dict:
    """Build the public report contract without starting a network client or container."""
    cases = []
    for i in range(5):
        results = []
        for scenario, patch, calls in (
            ("direct", "gold", 1),
            ("repair", "gold", 2),
            ("near_miss", "near_miss", 1),
            ("out_of_scope", "none", 2),
            ("malformed", "none", 2),
            ("rate_limit", "none", 1),
        ):
            submitted = patch != "none"
            results.append(
                {
                    "scenario": scenario,
                    "patch": patch,
                    "calls": calls,
                    "matched": True,
                    "status": "pending_review" if submitted else "failed",
                    "diagnosis": None if submitted else f"fixture_{scenario}",
                    "events": ["queued", "retrieving", "preview" if submitted else "failed"],
                    "hidden_passed": patch == "gold" if submitted and docker else None,
                }
            )
        cases.append(
            {
                "slug": f"example-{i}",
                "title": f"结算规则 {i}",
                "target": f"shop/rule_{i}.py",
                "rank": i + 1 if i < 4 else None,
                "runs": results,
                "oracle": {
                    "baseline": {
                        "visible": 3,
                        "visible_failed": 0,
                        "hidden": 4,
                        "hidden_failed": 3,
                    },
                    "gold": {"visible": 3, "visible_failed": 0, "hidden": 4, "hidden_failed": 0},
                    "near_miss": {
                        "visible": 3,
                        "visible_failed": 0,
                        "hidden": 4,
                        "hidden_failed": 1,
                    },
                }
                if docker
                else None,
            }
        )
    return {
        "schema": 1,
        "mode": "fixture",
        "passed": True,
        "summary": {
            "cases": 5,
            "runs": 30,
            "matched": 30,
            "calls": 45,
            "retrieved_at_3": 3,
            "repaired": 5,
            "semantic_misses": 5 if docker else None,
            "handoffs": 10,
        },
        "cases": cases,
    }


class Markup(HTMLParser):
    def __init__(self, html: str):
        super().__init__(convert_charrefs=True)
        self.nodes = []
        self.data = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.nodes.append((tag, dict(attrs)))

    def handle_data(self, data):
        self.data.append(data)


def test_reproducible_offline_document_with_matrix_witnesses():
    report = fixture()
    original = deepcopy(report)
    html = render(report)
    assert html == render(original)
    assert report == original
    assert "<title>RepoMind · Agent 验收台</title>" in html
    assert "固定 HTTP 响应" in html and "没有模型推理" in html
    assert "OpenAI 封装格式" in html and "自动评审" in html
    assert "已核实 10 个交付包" in html and "45 次固定响应调用" in html
    assert "✓ 执行失败" in html
    assert "检索第 4 位" in html and "检索未命中" in html
    doc = Markup(html)
    links = [
        attrs["href"][1:]
        for tag, attrs in doc.nodes
        if tag == "a" and attrs["href"].startswith("#run-")
    ]
    ids = [attrs["id"] for tag, attrs in doc.nodes if tag == "tr" and "id" in attrs]
    expected = {f"run-{case:02}-{scene:02}" for case in range(1, 6) for scene in range(1, 7)}
    assert set(links) == set(ids) == expected
    assert len(links) == len(ids) == 30
    assert sum(tag == "details" for tag, _ in doc.nodes) == 5


def test_near_miss_and_hidden_test_are_not_reported_as_model_skill():
    html = render(fixture())
    assert "进入待评审，不等于行为正确" in html
    assert "隐藏测试拦截" in html and "隐藏未通过" in html
    assert "原始版本" in html and "参考补丁" in html and "近似错误" in html
    assert html.count("可见 3/3") == 15
    assert html.count("隐藏 3/4") == 5 and html.count("隐藏 4/4") == 5
    assert "自动评审与行为验证分别记录" in html
    assert "不代表人工验收" in html


def test_protocol_only_does_not_fabricate_docker_or_package_results():
    report = fixture(docker=False)
    report["adapter"] = "anthropic"
    del report["summary"]["handoffs"]
    html = render(report)
    assert "Anthropic 封装格式" in html and "已核实" not in html
    assert "Docker 行为验证 · 未执行" in html and "未运行容器测试" in html
    assert 'class="oracle"' not in html and "隐藏通过" not in html and "隐藏未通过" not in html


def test_failure_annotation_and_shuffled_scenario_links():
    report = fixture()
    report["passed"] = False
    report["summary"]["matched"] = 29
    first = report["cases"][0]["runs"]
    first[2].update(matched=False, hidden_passed=True, diagnosis="unexpected_reference")
    first.reverse()
    html = render(report)
    assert "本轮存在偏差" in html
    assert '<a class="bad" href="#run-01-03">' in html
    mismatch = html.split('<tr id="run-01-03">', 1)[1].split("</tr>", 1)[0]
    assert "unexpected_reference" in mismatch and "近似错误" in mismatch
    assert "存在偏差" in mismatch


def test_untrusted_fields_cannot_add_active_markup_or_external_resources():
    report = fixture()
    attack = (
        '"><img src=x onerror=bad()><script>evil()</script></style><a href="https://bad.invalid/">'
    )
    report["adapter"] = attack
    report["dataset_sha256"] = attack
    report["cases"][0]["runs"][0]["issues"] = [attack]
    case = report["cases"][0]
    case.update(title=attack, slug=attack, target="folder/\u202e" + attack)
    case["runs"][0].update(status=attack, patch=attack, events=[attack], diagnosis=attack)
    html = render(report)
    assert attack not in html and "&lt;script&gt;" in html
    assert "\u202e" not in html and r"\u202e" in html
    doc = Markup(html)
    for tag, attrs in doc.nodes:
        assert tag not in {
            "script",
            "link",
            "img",
            "iframe",
            "svg",
            "object",
            "embed",
            "form",
            "base",
        }
        assert all(not attr.startswith("on") for attr in attrs)
        assert "src" not in attrs and "style" not in attrs
        if "href" in attrs:
            assert attrs["href"].startswith("#")
    assert attack in doc.data
    style = re.search(r"<style>(.*?)</style>", html, re.S).group(1)
    assert "url(" not in style.lower() and "@import" not in style.lower()
    expected_hash = base64.b64encode(hashlib.sha256(style.encode()).digest()).decode("ascii")
    policies = [
        attrs["content"]
        for tag, attrs in doc.nodes
        if tag == "meta" and attrs.get("http-equiv") == "Content-Security-Policy"
    ]
    assert len(policies) == 1
    assert "default-src 'none'" in policies[0] and "base-uri 'none'" in policies[0]
    assert (
        f"style-src 'sha256-{expected_hash}'" in policies[0] and "unsafe-inline" not in policies[0]
    )


@pytest.mark.parametrize(
    "field", ["runs", "matched", "calls", "semantic_misses", "repaired", "handoffs"]
)
def test_counts_cannot_inject_attributes(field):
    report = fixture()
    report["summary"][field] = '1" onclick="bad()'
    with pytest.raises(ValueError):
        render(report)


def test_unknown_evaluation_cannot_be_relabelled_as_a_fixture():
    report = fixture()
    report["mode"] = "unexpected"
    with pytest.raises(ValueError):
        render(report)
