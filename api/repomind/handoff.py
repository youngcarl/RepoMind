"""Portable, reproducible change package. Never send it to a Git host automatically."""

from __future__ import annotations

import io
import json
import zipfile
from hashlib import sha256

from . import external_receipt
from .impact import Impact, for_patch, review_notes
from .materialize import apply_patch
from .snapshots import digest

LEGACY_README = (
    "RepoMind | Downloaded review package\n"
    "source/ contains the normalized indexed snapshot BEFORE changes, not a Git clone.\n"
    "Inspect PR.md, verification.json and change.patch. Do not run unfamiliar source.\n"
    "In a fresh extracted directory, check and apply with:\n"
    "  cd source\n  git apply --check ../change.patch\n  git apply ../change.patch\n"
    "Run your normal CI and publish a pull request separately.\n"
)
README = (
    "RepoMind | Review package v2\n"
    "First check this ZIP from a trusted RepoMind checkout, before extracting:\n"
    "  python -I -S scripts/verify_handoff.py HANDOFF.zip\n"
    "Supply --expect-task, --expect-base and --expect-patch from a trusted review record.\n"
    "Hashes check consistency, not authorship. Do not run unfamiliar code.\n"
    + LEGACY_README.split("\n", 1)[1]
)


def integrity(info: dict, pr: str, readme: str, result: str) -> dict:
    """Checksums, not a signature. Bind every manifest value except the checksum itself."""
    fields = {
        "pr_sha256": sha256(pr.encode()).hexdigest(),
        "readme_sha256": sha256(readme.encode()).hexdigest(),
        "result_revision": result,
    }
    fields["manifest_sha256"] = digest({**info, "integrity": fields})
    return fields


def _block(value):
    """Keep repository/model content out of links, mentions and rendered HTML."""
    return "\n".join("    " + line for line in str(value).splitlines())


def audit_sections(impact, results, review, receipt, discussions):
    origin = []
    if receipt and receipt.get("schema") == "repomind.intake/v1":
        origin = [
            "## 外部变更来源",
            _block(
                f"提交人声明：{receipt['producer']}（未经身份验证）\n"
                f"输入 SHA-256：{receipt['raw_sha256']}\n"
                f"风险策略：{receipt['gate_schema']} · {receipt['verdict']} · "
                f"{receipt['findings']} 项提示\n未调用模型，未执行外部代码。"
            ),
        ]
        receipt = None
    checks = "\n".join(f"{c['name']}  [{c['status']}]  {c['detail']}" for c in results)
    incomplete = any(c["status"] == "skipped" for c in results)
    return [
        *origin,
        *(
            [
                "## 模型外发范围",
                _block(
                    f"授权摘要 {receipt['digest']} · 候选 {len(receipt['inventory'])} 个文件 · "
                    f"排除 {len(receipt['excluded_paths'])} 个文件"
                    + (
                        "\n固定关注（不强制修改）：\n" + "\n".join(receipt["pinned_paths"])
                        if receipt.get("pinned_paths")
                        else ""
                    )
                ),
                "排除仅限制模型上下文，不裁剪交付包中的原始快照。请按仓库权限保管该包。",
            ]
            if receipt
            else []
        ),
        "## 变更影响",
        _block(review_notes(impact)),
        "## 验证结果",
        _block(checks),
        "部分检查已跳过，请补齐后再合并。"
        if incomplete
        else "当前检查已通过，仍需目标仓库的完整 CI。",
        *(
            [
                "## 行讨论",
                f"已解决 {len(discussions['resolved'])} 条行讨论。正文仅在工作区内可见。",
            ]
            if discussions
            else []
        ),
        "## 复核意见",
        _block(review["actor"] + " · " + review["at"] + "\n" + review["comment"]),
        "## 回退",
        "若已单独提交该变更，请使用 Git revert 回退对应提交并重新运行测试。",
    ]


def render_pr(task, repo, impact: Impact, receipt=None, discussions=None):
    evidence = "\n".join(f"{r['path']}:{r['start']}-{r['end']} · {r['symbol']}" for r in task.refs)
    return (
        "\n\n".join(
            [
                "# RepoMind · 变更提案 " + task.id[:8],
                "这是供人工提交的 PR 草稿，尚未推送、建单或合并。",
                "## 需求",
                _block(task.prompt),
                "## 变更说明",
                _block(task.summary),
                "## 实施计划",
                _block("\n".join(f"{i}. {s}" for i, s in enumerate(task.plan, 1))),
                "## 基线与引用",
                _block(repo.name + " @ " + repo.revision + "\n" + evidence),
                *audit_sections(impact, task.checks, task.review, receipt, discussions),
            ]
        )
        + "\n"
    )


def package(task, repo, *, receipt=None, discussions=None):
    if task.status != "approved" or not task.review or task.review.get("decision") != "approve":
        raise ValueError("尚未通过独立评审")
    impact = for_patch(repo.graph, task.diff)
    info = {
        "impact": impact,
        "version": 1,
        "repository": repo.name,
        "snapshot": repo.revision,
        "task_id": task.id,
        "mode": task.mode,
        "model": task.model,
        "usage": task.usage,
        "checks": task.checks,
        "review": task.review,
        "created_by": task.requested_by,
        "patch_sha256": sha256(task.diff.encode()).hexdigest(),
        "source_files": {
            p: sha256(text.encode()).hexdigest() for p, text in sorted(repo.files.items())
        },
    }
    if task.mode == "external":
        if (
            task.review.get("handoff_version") != 2
            or task.review.get("intake_digest") != digest(receipt)
            or not external_receipt.valid(
                receipt, info["patch_sha256"], digest(apply_patch(repo.files, task.diff))
            )
        ):
            raise ValueError("外部提案收据与审批不符")
        info["intake"] = receipt
    elif receipt is not None:
        info["context"] = receipt
    if discussions:
        info["discussions"] = discussions
    pr = render_pr(task, repo, impact, receipt, discussions)
    readme = LEGACY_README
    if "handoff_version" in task.review:
        if (
            task.review["handoff_version"] != 2
            or task.review.get("base_revision") != repo.revision
            or task.review.get("patch_sha256") != info["patch_sha256"]
            or digest(repo.files) != repo.revision
        ):
            raise ValueError("复核记录与任务不符")
        # Legacy approvals retain the original byte format; no backfilled approvals.
        info["version"] = 2
        result = digest(apply_patch(repo.files, task.diff))
        readme = README
        info["integrity"] = integrity(info, pr, readme, result)
    contents = {
        "PR.md": pr,
        "change.patch": task.diff,
        "verification.json": json.dumps(info, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        "README.txt": readme,
        **{"source/" + p: v for p, v in repo.files.items()},
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for path, value in sorted(contents.items()):
            meta = zipfile.ZipInfo(path, date_time=(1980, 1, 1, 0, 0, 0))
            meta.create_system = 3
            meta.external_attr = 0o100644 << 16
            z.writestr(meta, value.encode(), compress_type=zipfile.ZIP_DEFLATED)
    return buf.getvalue()
