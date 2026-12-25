"""Check a RepoMind review ZIP in memory, offline. No extraction, execution or third-party imports."""

import argparse
import json
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))
from repomind import indexer  # noqa: E402
from repomind.handoff_archive import MAX_ARCHIVE_BYTES  # noqa: E402
from repomind.handoff_check import VerificationError, verify  # noqa: E402

LABELS = {
    "archive": "交付包结构、大小或压缩数据无效",
    "manifest": "清单格式无效或字段不完整",
    "version": "不支持此交付包版本",
    "legacy": "旧版包缺少完整性记录；仅需兼容核对时显式添加 --allow-legacy",
    "baseline": "基线或文件摘要不一致",
    "patch": "补丁无法在基线上逐字复现",
    "review": "审批记录缺失或绑定不一致",
    "discussions": "讨论版本或变更行锚点不一致",
    "context": "模型范围收据不一致或变更越界",
    "usage": "用量声明不一致",
    "integrity": "交付文档、结果快照或清单摘要不一致",
    "checks": "静态复核失败或验证记录不一致",
    "impact": "依赖影响或候选测试与重新计算结果不符",
    "document": "PR 文档中的基线、检查或审批记录不匹配",
    "input": "无法读取本地交付包，请检查文件路径及权限",
    "target": "无法读取或核对试应用目标 ZIP",
    "target_legacy": "试应用要求 v2 交付包",
}


class Anchor(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        size = 32 if self.dest == "task" else 64
        if getattr(namespace, self.dest) is not None or not re.fullmatch(
            rf"[0-9a-f]{{{size}}}", values
        ):
            parser.error(f"{option_string} requires exactly one {size}-digit lowercase hex value")
        setattr(namespace, self.dest, values)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("package", type=Path, help="本地交付包 ZIP")
    parser.add_argument("--json", action="store_true", help="输出不含源码、路径、人员名的 JSON")
    parser.add_argument(
        "--allow-legacy", action="store_true", help="允许旧版 v1，无法独立校验文档摘要"
    )
    parser.add_argument(
        "--target", type=Path, metavar="ZIP", help="只读试应用到另一份源码 ZIP（仅 v2）"
    )
    for name in ("task", "base", "patch", "context", "result", "archive", "target", "intake"):
        parser.add_argument(
            "--expect-" + name,
            dest="target_hash" if name == "target" else name,
            action=Anchor,
            metavar="HEX",
            help="外部可信记录中的 " + name,
        )
    args = vars(parser.parse_args(argv))
    path = args.pop("package")
    as_json = args.pop("json")
    legacy = args.pop("allow_legacy")
    target = args.pop("target")
    target_hash = args.pop("target_hash")
    if target is None and target_hash is not None:
        parser.error("--expect-target requires --target")
    if target is not None and legacy:
        parser.error("--target requires v2; remove --allow-legacy")
    expected = {key: v for key, v in args.items() if v is not None}
    if target_hash is not None:
        expected["target"] = target_hash
    try:
        if not path.is_file():
            raise VerificationError("input")
        with path.open("rb") as stream:
            data = stream.read(MAX_ARCHIVE_BYTES + 1)
        raw_target = None
        if target is not None:
            try:
                if not target.is_file():
                    raise VerificationError("target")
                with target.open("rb") as stream:
                    raw_target = stream.read(indexer.MAX_ARCHIVE_BYTES + 1)
            except OSError:
                raise VerificationError("target") from None
        result = verify(data, expected=expected, allow_legacy=legacy, target=raw_target)
    except (OSError, VerificationError) as error:
        code = error.code if isinstance(error, VerificationError) else "input"
        if as_json:
            print(json.dumps({"ok": False, "code": code}))
        else:
            reason = (
                "外部可信记录不匹配"
                if code.startswith("expect_")
                else LABELS.get(code, "未通过核对")
            )
            print(f"复核未通过 [{code}]：{reason}", file=sys.stderr)
        return 1
    if as_json:
        print(json.dumps(result, sort_keys=True))
    else:
        print("已核对交付包内部一致性 · v" + str(result["version"]))
        if result["version"] == 1:
            print("旧版兼容模式：文档及历史审批可能缺少摘要绑定。")
        print(
            f"任务 {result['task_id']}\n基线 {result['base_revision']}\n补丁 {result['patch_sha256']}"
        )
        print(f"结果 {result['result_revision']}\n整包 {result['archive_sha256']}")
        print(
            f"变更 {result['changed_files']} 文件 · 已解决讨论 {result['resolved_threads']} 条 · "
            f"候选测试 {result['candidate_tests']} 个 · 原记录跳过 {result['skipped_checks']} 项"
        )
        print("外部核对：" + (", ".join(result["expectations"]) or "无，仅检查内部一致性"))
        print("未验证来源签名、模型实际外发或私有讨论正文；未执行包内代码及测试，仍需可信 CI。")
        if target is not None:
            trial = result["transplant"]
            labels = {
                "ready": "可试应用，仍需独立评审与 CI",
                "already_applied": "变更已存在",
                "conflict": "存在冲突，未生成部分补丁",
                "blocked": "静态检查或结果重建未通过",
            }
            print(f"目标 {trial['target_revision']} · 导入 {trial['target_files']} 个源文件")
            print(f"试算：{labels[trial['status']]} · 未写入，原审批不适用于新目标")
            if trial["result_revision"]:
                print(f"预计版本 {trial['result_revision']}")
    return 0 if result["ok"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
