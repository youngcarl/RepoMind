"""GitLab Code Quality export: stable locations, no source or machine paths."""

from collections import Counter

from .snapshots import digest


def render(report):
    rows = []
    duplicates = Counter()
    for item in report["findings"]:
        before = item["side"] == "before"
        title = item["message"]
        if before:
            title = f"基线第 {item['line']} 行（按文件汇总）：{title}"
        key = (item["code"], item["path"], item["side"], item["line"])
        duplicates[key] += 1
        rows.append(
            dict(
                check_name="repomind/" + item["code"],
                description=title,
                fingerprint=digest(["gitlab/v1", *key, duplicates[key]]),
                location={"path": item["path"], "lines": {"begin": 1 if before else item["line"]}},
                severity="blocker" if item["severity"] == "block" else "major",
            )
        )
    if report["omitted"]:
        rows.append(
            dict(
                check_name="repomind/OMITTED",
                description=f"另有 {report['omitted']} 项未展开，请拆分补丁后复核。",
                fingerprint=digest(["gitlab/v1", "OMITTED", report["changed"]]),
                location={"path": report["changed"][0], "lines": {"begin": 1}},
                severity="major",
            )
        )
    return rows
