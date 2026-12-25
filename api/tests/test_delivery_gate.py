"""Control Vite entry and lazy assets with tiny local fixtures, no Node dependency."""

import pytest

from scripts import check_delivery as gate


@pytest.fixture
def site(tmp_path):
    assets = tmp_path / "assets"
    assets.mkdir()
    hashes = [f"{i:064x}" for i in range(10)]
    exercise = {"cases": [{"choices": [{"patch_sha256": h} for h in hashes]}]}
    (tmp_path / "index.html").write_text(
        '<script type="module" src="/assets/index-00000000.js"></script><link rel="stylesheet" href="/assets/main-aaaaaaaa.css">'
    )
    (assets / "main-aaaaaaaa.css").write_text("p{}")
    (assets / "detail-12345678.css").write_text("b{}")
    js = 'import{f}from"./vendor-11111111.js";const c="assets/detail-12345678.css";'
    for panel in gate.PANELS:
        js += "import(`./" + panel + "-11111111.js`);"
        body = 'import{a}from"./index-00000000.js";'
        if panel == "DecisionLab":
            body += "const hashes=" + repr(hashes)
        (assets / f"{panel}-11111111.js").write_text(body)
    (assets / "index-00000000.js").write_text(js)
    (assets / "vendor-11111111.js").write_text("export const f=1")
    return tmp_path, exercise


def test_shared_script_and_dynamic_cycles_count_once(site):
    report = gate.inspect_dist(*site)
    assert len(report["deferred"]) == 6
    assert report["initial"] == ["index-00000000.js", "vendor-11111111.js"]
    assert report["js"] == sum(
        (site[0] / "assets" / name).stat().st_size for name in report["initial"]
    )
    assert report["css"] == 3 and report["total_js"] > report["js"]


@pytest.mark.parametrize(
    "name",
    ["vendor-11111111.js", "InsightsView-11111111.js", "main-aaaaaaaa.css", "detail-12345678.css"],
)
def test_missing_asset(site, name):
    (site[0] / "assets" / name).unlink()
    with pytest.raises(ValueError, match="Missing"):
        gate.inspect_dist(*site)


@pytest.mark.parametrize(
    "change", ["eager", "bad-digest", "leak", "orphan", "external", "oversize", "preload"]
)
def test_reject_broken_or_regressed_delivery(site, change):
    root, data = site
    js = root / "assets" / "index-00000000.js"
    entry = root / "index.html"
    if change == "eager":
        js.write_text(js.read_text() + ';import "./InsightsView-11111111.js"')
    elif change == "bad-digest":
        data["cases"][0]["choices"][4]["patch_sha256"] = "f" * 64
    elif change == "leak":
        js.write_text(js.read_text() + ';const digest="' + "0" * 64 + '"')
    elif change == "orphan":
        (js.parent / "lost-12345678.js").write_text("export {}")
    elif change == "external":
        entry.write_text(entry.read_text() + '<script src="https://fixture.invalid/a.js"></script>')
    elif change == "oversize":
        js.write_text(js.read_text() + "x" * gate.JS_LIMIT)
    else:
        entry.write_text(
            entry.read_text() + '<link rel="modulepreload" href="/assets/InboxView-11111111.js">'
        )
    with pytest.raises(ValueError):
        gate.inspect_dist(*site)
