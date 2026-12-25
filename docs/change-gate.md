# 变更门禁：让评审和 CI 复用同一套检查

拿到一份补丁，先在内存中复现候选源码，再比较两个快照。门禁不连接模型，不解压到工作树，也不运行导入代码、测试或 Git 钩子。**通过只表示已实现的规则没有发现待处理项，不代表功能正确或已经获得批准。**

## 两分钟验证

在项目根目录，用安装了 `api/requirements.lock` 的 Python 环境运行（例如 Windows 下的 `.venv\Scripts\python.exe`）。本工具与仅依赖标准库的 [交付包复核器](handoff-check.md) 不同，不能添加 `-S`。

```bash
python -I scripts/change_gate.py --self-test
```

此命令独立执行，不接受其他参数。它在内存中依次检查：兼容的可选参数、破坏已有调用的必填参数、恒真断言、不可解析基线上出现的高风险操作。预期结果依次为 `pass / review / block / block`，且总结果 `ok` 为真。它验证当前安装的运行链路，不是模型评测或用户代码测试。

## 两种正式输入

```bash
python -I scripts/change_gate.py --base source.zip --patch change.patch
python -I scripts/change_gate.py --handoff approved.zip
python -I scripts/change_gate.py --handoff approved.zip --policy team.json --format sarif > gate.sarif
```

- 第一种输入：原仓库源码 ZIP（最长 8 MiB）和 RepoMind **规范化** UTF-8 LF 补丁（最长 64 KiB，最多四个已有文件）。沿用源码导入规则，未纳入快照的目录、文件类型、不可解码或疑似敏感内容不在检查范围；查看 `source_files` 与 `base_revision` 确认实际基线。补丁上下文、行号或格式不一致即失败。原始 Git 输出不是此命令的输入。
- 第二种输入：v2 交付包。先验证审批与文档、补丁、源码的内部一致性，再用**当前版本**的规则重新评估；不接受旧版或损坏的包。不验证签名或作者身份。
- 退出码：`0` 表示 pass；`1` 表示 review（需要复核）或 block（规则阻止）；`2` 表示参数、摘要或输入无效。三者都不等于自动合并。流水线应保留原始退出码，先判断输入有效再发布 SARIF。输入错误只输出 `repomind.gate-error/v1` JSON，避免把路径和异常内容回显到日志。
- 可选绑定：`--expect-archive`（输入 ZIP 字节）、`--expect-base`、`--expect-patch`、`--expect-result`、`--expect-policy`。每项接一个来自**独立可信渠道**的小写摘要，分别对应 JSON 中的 `archive_sha256`、`base_revision`、`patch_sha256`、`result_revision`、`policy_digest`。重复或不匹配即失败。从同一不受信任的包中读取摘要再回填，没有额外的信任价值。

## 收紧团队策略

保存在受保护分支或独立的流水线配置中，**不要使用待评审补丁自行提供的工具或策略**。以下为 `team.json`：

```json
{
  "schema": "repomind.gate-policy/v1",
  "review_paths": ["shop/"],
  "block_paths": ["shop/pricing.py"]
}
```

精确区分大小写，文件名完整匹配，目录以斜杠结尾。不支持通配符、父级跳转、未知字段或重复 JSON 键；文件上限 16 KiB，每类最多 32 项。重叠时选择 block。排序去重后的规则参与摘要计算，不能豁免原有检查。代码入口为 `repomind.change_gate.assess(before, after, policy=...)`，不传策略时仍执行内置规则。

## 结果与边界

| 规则 | 能发现的变化 | 不做的推断 |
| --- | --- | --- |
| PY | 新语法或编译错误、高风险操作计数增加、新增或改写的豁免注释 | 不追踪跨模块别名，不认证代码安全 |
| TEST | 复用[测试变化](test-changes.md)，标记测试删除、断言减弱、跳过和不可达断言等；测试比较超过 80 条时阻止并建议拆分 | 不运行测试，不估算测试覆盖率 |
| API | 模块或类公开定义、同步方式、形参约束、静态绑定、FastAPI 与 Flask 字面量路由消失 | 不解析动态注册、继承、重导出、装饰器内部或运行时类型 |
| JSON | 重复键、对象键删除、类型变化、含 properties 的对象新增 required 项 | 不逐项匹配数组，不做完整 JSON Schema 校验 |
| UNSUPPORTED | 不具备语义规则的文件一律转人工 | 不将未检查内容视为通过 |

默认 `repomind.gate/v1` JSON，先列 block，再按路径、行、版本侧和规则编号稳定排序。最多展示 100 条，`total` / `omitted` 指门禁发现项总数与截断项数；同类文件级或结构级风险可能合并，不是缺陷数。位置从第 1 行起，`side` 为 before 或 after，文件级检查用第 1 行定位。输出包含仓库相对路径，不包含源码片段、评语或本机绝对路径，分享前仍需确认路径可公开。

`--format sarif` 使用 SARIF 2.1.0 结构，block 映射为 error，review 映射为 warning。对已消失的旧行只标文件位置，原行号放在结果 properties 中，避免错标到新代码；相对 URI 按 [GitHub SARIF 文档](https://docs.github.com/en/code-security/code-scanning/integrating-with-code-scanning/sarif-support-for-code-scanning) 编码。该命令只生成文件，不上传或发布检查。

## GitLab 合并请求

用 `python -I scripts/change_gate.py --handoff approved.zip --format gitlab` 输出 [Code Quality JSON 数组](https://docs.gitlab.com/ci/testing/code_quality/#code-quality-report-format)，在可信流水线中交给 `artifacts:reports:codequality`。仅当进程返回 0 或 1 时保存报告；2 表示输入无效，应让作业失败，不能把错误对象当数组发布。退出码 1 仍表示需要处理，不能因收集报告而忽略。

删除行只在描述中注明原位置，按文件首行汇总。指纹包含规则、相对路径、方向、行号和同位置序号；行号变化会影响跨提交归并。报告不包含源码，但包含路径，应限制制品读取权限。未上传 GitLab，未修改远端 MR。

## 流水线直接接入原始 Git 变更

```sh
python -I scripts/change_gate.py --base base.zip --git-diff incoming.diff --format json
python -I scripts/change_gate.py --base base.zip --git-diff incoming.diff --format sarif
python -I scripts/change_gate.py --base base.zip --git-diff incoming.diff --format gitlab
```

`--git-diff` 与只接受规范补丁的 `--patch` 互斥。前者先核对原始差异，在内存规范化，独立重放后再检查规则。JSON 报告返回原始字节 `raw_sha256` 与规范补丁 `patch_sha256`，可用 `--expect-raw` 与 `--expect-patch` 同时校验。交付包入口 `--handoff` 支持 `--expect-intake`，只匹配可信审批记录给出的导入摘要。

使用可信的 RepoMind 版本及策略，待审分支只提供数据。CI 中不要把待审分支里的扫描脚本或策略作为信任根。不要对返回码 2 的错误对象执行 SARIF 或 Code Quality 上传。
