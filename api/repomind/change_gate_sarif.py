"""SARIF 2.1.0 rendering without source snippets or workstation paths."""

from __future__ import annotations

from urllib.parse import quote


def render(report):
    rules = {}
    results = []
    for finding in report["findings"]:
        code = finding["code"]
        rules[code] = {"id": code, "shortDescription": {"text": finding["message"]}}
        location = {"artifactLocation": {"uri": quote(finding["path"], safe="/")}}
        # A baseline line can have disappeared or moved. Never anchor it to a different statement.
        if finding["side"] == "after":
            location["region"] = {"startLine": finding["line"]}
        results.append(
            {
                "ruleId": code,
                "level": "error" if finding["severity"] == "block" else "warning",
                "message": {"text": finding["message"]},
                "locations": [{"physicalLocation": location}],
                "properties": {"side": finding["side"], "line": finding["line"]},
            }
        )
    properties = {
        k: report[k]
        for k in (
            "schema",
            "verdict",
            "total",
            "omitted",
            "executed_tests",
            "base_revision",
            "patch_sha256",
            "result_revision",
            "policy_digest",
        )
    }
    driver = {"name": "RepoMind change gate", "rules": [rules[k] for k in sorted(rules)]}
    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [{"tool": {"driver": driver}, "results": results, "properties": properties}],
    }
