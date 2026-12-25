# 交付包离线复核

拿到同事发来的 ZIP，先回答两个问题：它是不是刚才评审的那个补丁？它应用到当时的源码后，会不会产生和系统里一样的快照？复核器直接读 ZIP，在内存中重建结果，不把包中代码写入工作树，也不导入或执行它。

## 用合成样例试一次

Python 3.12，在**可信 RepoMind 项目根目录**执行，不需要启动服务、安装依赖、配置模型、Git 或 Docker。第一条命令生成带有合成审批记录的样例，输出必须是不存在的 ZIP 路径；第二条检查样例，使用独立于下载文件的预期结果。

```powershell
python -I -S scripts/sample.py --handoff release/orbit-handoff.zip
python -I -S scripts/verify_handoff.py release/orbit-handoff.zip --expect-result 94fe7ed64fbb641ec7f3b051a9c86dcafb2a18b486eaf0f1c3a3ae57343a17fb
```

预期结果是 10 个源文件、2 个变更文件、1 个候选测试文件。样例生成时没有运行容器测试，跳过 1 项。将预期结果最后一位改成 `0`，应得到 `expect_result` 和退出码 1。这里的结果标识是规范化文件集合的摘要，不是 Git 提交号。

## 在评审页使用

1. 进入已批准任务，下载交付包。展开 **离线复核**，复制带任务、基线和补丁标识的命令，远程任务还会包含外发范围摘要。这些值来自评审页的任务记录，不是从 ZIP 中回读。
2. 核对命令来源。请在可信的 RepoMind 根目录执行，不从待检查包中启动脚本。把 ZIP 参数换为下载路径（有空格时加引号），不需要解压。复核器不读登录密钥，也不访问服务。
3. 已生成派生快照时，可再指定 `--expect-result` 加目标快照完整版本。若交接系统单独提供整包的可信摘要，可再传 `--expect-archive`。文件重新压缩后整包摘要通常会改变，即使成员内容没变。
4. 复核通过后仍要检查代码，并在可信环境中跑完整 CI。没有提供外部记录时，结果只说明包内信息自洽。

![移动端从可信审批记录生成的复核命令](images/handoff-check-mobile.jpg)

## 自动化接口

```text
python -I -S scripts/verify_handoff.py HANDOFF.zip [--json] [--allow-legacy]
  [--expect-task HEX32] [--expect-base HEX64] [--expect-patch HEX64]
  [--expect-context HEX64] [--expect-result HEX64] [--expect-archive HEX64]
  [--target SOURCE.zip [--expect-target HEX64]]
```

每个预期参数最多一次，只接受严格小写十六进制。仅 v2 可用 `--target`，不能与旧版兼容开关并用。`--expect-target` 要求同时传入目标 ZIP；除此外参数相互独立，指定的每一项都必须匹配。不要把包内自报值当作外部可信记录。

|退出码|含义|
|---|---|
|0|结构、内容一致性、静态复核和全部指定的预期值均符合。不是对作者身份、业务结果或代码安全性的证明。|
|1|输入不可读、内容不一致、超限或外部记录不匹配。加 `--json` 返回如 `{"ok":false,"code":"expect_patch"}`，不含成员路径、源码、评论和底层异常。|
|3|仅[跨快照试应用](transplant.md)：交付包复核通过，但目标存在冲突或静态复核、重建失败。|
|2|命令参数错误，包括重复或格式不正确的预期值。由参数解析器写入标准错误，不保证 JSON。|

成功 JSON 包含 `version`、`task_id`、`archive_sha256`、`base_revision`、`patch_sha256`、`result_revision`、`context_digest`（回放为 null）、`source_files`、`changed_files`、`candidate_tests`、`resolved_threads`、`skipped_checks` 与已核对的 `expectations` 名称。标识仍属项目元数据。始终明确 `authenticated:false` 和 `executed_tests:false`。

## 复核范围

- **容器格式**：先检查单盘 ZIP32 的目录、文件头、成员区间和解压预算，再逐个验证 STORE 或 DEFLATE 数据、实际长度、CRC 和 UTF-8。拒绝重复、文件与目录冲突、路径别名、符号链接、加密、ZIP64、未知附加元数据或多余成员。仅允许四个顶层文件及 `source/` 中的基线和相应空目录。压缩包和清单分别限 8 MiB，源文件最多 300 个、总量 2 MiB、单个 128 KiB，补丁 64 KiB、PR 草稿 512 KiB、说明 8 KiB。超出限制的合法包也可能被拒绝。
- **源码与补丁**：逐文件比对 SHA-256 和完整快照版本，按区块行号精确应用补丁，并要求重新生成的补丁一致。只在内存中计算结果，不执行 Git 命令。重新解析基线索引，复算依赖链、受影响文件和候选测试。复跑现有静态规则，包括 Python 语法解析与编译检查；编译不等于执行。容器测试的通过记录只作声明检查。
- **流程约束**：审批的基线和补丁需匹配，评审人与作者不能相同。已解决行讨论必须指向实际增删行，事件数为每条三个。远程任务检查候选、排除、固定、预算、变更范围与用量关系。清单未附私有讨论原文、路由细节及完整规划上下文，所以无法据此重算讨论和授权摘要，亦无法证明模型实际收到过什么。
- **文档与版本**：新审批绑定 `handoff_version:2`，清单新增 `integrity`，记录结果快照、PR 草稿和 README 摘要，以及移除 `manifest_sha256` 自身后按项目规范序列化的整个清单摘要。复核器还重建 PR 中的复核意见、影响和检查段落。旧审批不补写字段，继续按 v1 导出。默认拒绝旧版，`--allow-legacy` 只允许仍符合其余检查的 v1；缺少文档、基线或审批摘要的部分无法追补，早期缺少范围收据的远程包仍会拒绝。

**摘要不是签名。** 能整体重写包的人也能重算内部摘要。要证明收到的正是某个文件，必须通过另一个可信渠道比对整包摘要。外部参数仅绑定指定字段，不会自动证明其他声明真实。

[解码器](../api/repomind/handoff_archive.py) · [内容复核](../api/repomind/handoff_check.py) · [语义反例](../api/tests/test_handoff_check.py) · [真实导出与子进程隔离测试](../api/tests/test_handoff_integration.py)

### 外部变更的额外核对

对于已批准的外部变更，从可信审批记录（不是待检查 ZIP）另取 `review.intake_digest`，在原有 `--expect-task`、`--expect-base`、`--expect-patch` 外添加 `--expect-intake <64位小写十六进制>`。它约束申报来源、输入文本摘要、规范补丁、候选快照和策略报告摘要。内置回放和远程任务没有导入凭据，不可使用该参数。收据不是数字签名，不能证明发送软件身份；仅导出摘要，不包含原始 Git 包头、工具聊天或模型上下文。
