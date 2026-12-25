import json
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.sample import SAMPLE_FILES


@pytest.fixture()
def demo(tmp_path):
    config = Config(database=f"sqlite:///{tmp_path}/demo.db", embedded=False)
    with TestClient(create_app(config)) as client:
        sample = client.get("/api/repos").json()[0]
        url = f"/api/repos/{sample['id']}/example"
        yield client, sample, url


def make_pair(demo):
    c, base, url = demo
    head = c.post(url, json={}).raise_for_status().json()
    return c, {"base": base["id"], "head": head["id"]}


def test_example_concurrent_clicks_are_idempotent(demo):
    c, base, url = demo
    tasks = c.get("/api/tasks").json()
    with ThreadPoolExecutor(4) as pool:
        ids = list(
            pool.map(lambda _: c.post(url, json={}).raise_for_status().json()["id"], range(6))
        )
    assert len(set(ids)) == 1
    repos = c.get("/api/repos").json()
    assert len(repos) == 2
    assert [r for r in repos if r["sample"]] == [base]
    assert c.get("/api/tasks").json() == tasks
    assert c.post(f"/api/repos/{ids[0]}/example", json={}).status_code == 404
    assert c.post(url, json={}, headers={"X-Demo-Role": "reviewer"}).status_code == 403
    assert "THRESHOLD_CENTS" not in SAMPLE_FILES["shop/pricing.py"]


def test_compare_swapping_changes_and_report_parity(demo):
    c, pair = make_pair(demo)
    res = c.get("/api/compare", params=pair)
    result = res.raise_for_status().json()
    assert res.headers["cache-control"] == "no-store"
    assert result["base"]["name"] == "orbit-shop" and result["head"]["name"] == "orbit-shop-v2"
    assert result["counts"] == dict(added=1, deleted=1, modified=2, renamed=1, unchanged=6)
    changes = result["changes"]
    assert changes[0]["path"] == "shop/pricing.py"
    assert changes[-1]["old_path"] == "tests/test_refunds.py"
    assert "tests/test_refund_policy.py" in result["tests"]
    assert "tests/test_refunds.py" in result["tests"]
    assert result["before"]["roots"] != result["after"]["roots"]
    for key in ("before", "after"):
        assert result[key]["affected"][0]["path"] == "shop/checkout.py"
    swapped = {"head": pair["base"], "base": pair["head"]}
    reverse = c.get("/api/compare", params=swapped).json()
    assert reverse["before"] == result["after"]
    assert reverse["after"] == result["before"]
    assert reverse["changes"][-1]["path"] == "tests/test_refunds.py"
    export = c.get("/api/compare/report", params=pair, headers={"X-Demo-Role": "reviewer"})
    assert export.headers["content-type"] == "application/zip"
    assert export.headers["content-disposition"].startswith("attachment;")
    with ZipFile(BytesIO(export.content)) as z:
        assert set(z.namelist()) == {"REPORT.html", "REPORT.md", "comparison.json"}
        assert json.loads(z.read("comparison.json")) == result
        assert all(b"from shop.promotion import" not in z.read(p) for p in z.namelist())


def test_api_describes_metadata_only_download(demo):
    c, _, _ = demo
    route = c.get("/openapi.json").json()["paths"]["/api/compare/report"]["get"]
    assert set(route["responses"]["200"]["content"]) == {"application/zip"}


def test_select_diff_for_one_path_only(demo):
    c, pair = make_pair(demo)

    def file(path):
        return c.get("/api/compare/diff", params={**pair, "path": path})

    result = file("shop/pricing.py").raise_for_status().json()
    assert "from shop.promotion import" in result["diff"]
    assert "class CheckoutTests" not in result["diff"]
    assert not result["omitted"]
    assert file("shop/promotion.py").json()["diff"].startswith("--- /dev/null")
    assert "+++ /dev/null" in file("tests/__init__.py").json()["diff"]
    assert file("tests/test_refund_policy.py").json()["diff"] == ""
    for missing in ("shop/orders.py", "tests/test_refunds.py", "../a.py", "unrelated.py"):
        assert file(missing).status_code == 404
    assert (
        c.get("/api/compare", params={"base": pair["base"], "head": pair["base"]}).status_code
        == 422
    )
    assert c.get("/api/compare", params={"base": pair["base"]}).status_code == 422
    assert c.get("/api/compare", params={"base": "f" * 32, "head": pair["head"]}).status_code == 404


def test_tenant_boundaries_and_identical_content(tmp_path):
    keys = {k * 32: Principal(k, "dev", "developer") for k in ("a", "b")}
    keys["r" * 32] = Principal("a", "reviewer", "reviewer")
    config = Config(database=f"sqlite:///{tmp_path}/team.db", embedded=False, demo=False, keys=keys)

    def auth(token):
        return {"Authorization": "Bearer " + token * 32}

    with TestClient(create_app(config)) as c:

        def upload(who):
            raw = BytesIO()
            with ZipFile(raw, "w") as z:
                z.writestr("demo.py", "def inc(x): return x + 1\n")
            return (
                c.post(
                    "/api/repos", files={"file": ("demo.zip", raw.getvalue())}, headers=auth(who)
                )
                .raise_for_status()
                .json()["id"]
            )

        a, duplicate, b = upload("a"), upload("a"), upload("b")
        same = c.get("/api/compare", params=dict(base=a, head=duplicate), headers=auth("r")).json()
        assert same["changes"] == [] and same["counts"]["unchanged"] == 1
        assert same["before"] is same["after"] is None
        assert c.post(f"/api/repos/{a}/example", json={}, headers=auth("a")).status_code == 403
        for side in (dict(base=a, head=b), dict(base=b, head=a)):
            for path in ("", "/report", "/diff"):
                url = "/api/compare" + path
                params = {**side, "path": "demo.py"}
                assert c.get(url, params=params, headers=auth("r")).status_code == 404
                assert c.get(url, params=params, headers=auth("b")).status_code == 404
                assert c.get(url, params=params).status_code == 401
