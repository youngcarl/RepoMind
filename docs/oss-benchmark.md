# 真实开源问题回归 · v1.1.52

本轮分别验证「检索是否能找到文件」「已有修复能否交付」「模型能否独立解决问题」。前两项不能替代最后一项。六题为人工选取的、能在 Python 3.12 隔离容器里验证的历史问题，不是随机抽样。上游代码可能在模型训练数据中出现，不能视为未见过的问题。

## 样本与证据

| 项目和固定基线 | 真实任务 | 参考修复 | 对应上游测试执行数 |
|---|---|---|---:|
| [Django](https://github.com/django/django/tree/3111b434e76e68a0c1bdb0e3f0c599b249b173ad) | [slugify 首尾分隔符行为改进](https://code.djangoproject.com/ticket/28694) | [上游实现](https://github.com/django/django/commit/0382ecfe020b4c51b4c01e4e9a21892771e66941) | 1 |
| Django | [解析 ISO 8601 负天数](https://code.djangoproject.com/ticket/32269) | [上游实现](https://github.com/django/django/commit/2a76f4313423a3b91caade4fce71790630ef9152) | 12 |
| [CPython](https://github.com/python/cpython/tree/67f04878debbcec60191cddbddf9c83e8b9b36fe) | [长单词在连字符处换行](https://github.com/python/cpython/pull/22721) | [上游实现](https://github.com/python/cpython/commit/b81c833ab51fb7d7f0f8eaace37f60ef7455aa85) | 62 |
| CPython | [日历格式化的非法月份](https://github.com/python/cpython/issues/126476) | [移植至共同基线](https://github.com/python/cpython/commit/cdc1dff33f43d410d9136b808b3d8cc3e7df82a9) | 36 |
| [pytest](https://github.com/pytest-dev/pytest/tree/9ea2a467823236f3ef24cc41bca44013736e1390) | [approx 格式化触发 FloatOperation](https://github.com/pytest-dev/pytest/issues/13530) | [上游实现](https://github.com/pytest-dev/pytest/commit/111685cc506fbaf87c105e67d68fbd881a47a84b) | 20 |
| pytest | [字典相同键不同顺序时误报](https://github.com/pytest-dev/pytest/pull/13815) | [移植并补充不同键保护](https://github.com/pytest-dev/pytest/commit/e95a843a5dbf8af618d0714705bbf97dfdb04044) | 20 |

共 151 次相关上游测试执行，其中两道 pytest 题使用同一组 20 项，不能说是 151 项不同单测。另有每题独立的行为断言；没有执行三个项目各自的全量测试。CPython 题验证旧版纯 Python 模块，不是编译整个解释器。pytest 使用固定的版本元数据并关闭插件自动发现。参考差异及上游许可见 [controls](../scripts/oss_cases/controls/)。

## 运行路径

1. 在仓库根目录按[启动说明](local-start.md)准备 Python 3.12 项目环境。需要 Git、Docker Linux 容器、Node.js、Chrome，源码检出还需构建前端。以下为 PowerShell：
```powershell
npm ci --prefix qa --ignore-scripts
npm ci --prefix web
npm run build --prefix web
docker pull postgres:17-alpine
docker pull python:3.12-slim-bookworm
$env:REPOMIND_TEST_IMAGE='python:3.12-slim-bookworm'
.\.venv\Scripts\python.exe -I scripts/oss_prepare.py
```
准备程序按照 SHA-256 校验 3 个 GitHub ZIP、8 个 PyPI wheel，缓存于 `.local/oss-bench/`。已有等价本地 Python 镜像时可切换为本地完整镜像名。容器不联网，不接触 API 密钥，不挂载工作树。

2. 各自从仓库根目录启动，二选一：
```powershell
# 仅验证外部补丁：不发起任何模型请求，不计入模型成功率。
.\.venv\Scripts\python.exe -I scripts/oss_bench.py --mode reference
# 远端解题：先把 OPENAI_API_KEY 注入当前进程；每题最多 3 次请求。
.\.venv\Scripts\python.exe -I scripts/oss_bench.py --mode openai
```
加 `--case slug` 可单独重跑一题。六题完整首轮与单题复测必须分别统计。v1.1.53 起，整批复测加 `--retry`；[两轮实测、独立修复与追加复测](oss-results.md)。默认使用 `https://api.openai.com/v1` 的 `gpt-4.1-mini`，没有本地推理或凭据回退。公开源代码的生产文件和项目原有测试可能进入模型输入；参考答案、独立回归程序和评测目标路径不作为解题提示。

3. 结果分目录写入 `.local/oss-bench/results/`。每题保留独立报告，提交了补丁时另存候选差异，交付成功时有 `review.zip`。模型模式使用正常的远程 Worker 和 Chrome 自动审批；参考模式使用外部补丁入口和独立评审账号的 API 审批。两者均不是人工业务批准，也不向 GitHub 推送变更。

## 如何判分

- 读取固定提交完整 ZIP，按问题文本在 Python 文件中先做词法排序，受原上传边界、路径及敏感信息筛选限制，再由 RepoMind 对选出的快照构建 AST/词法索引。并非把整个项目送给模型。只遮蔽命中凭据规则的独立注释行，其余疑似敏感文件不纳入；Git 再对未遮蔽的原文件校验。
- 每题独立运行，先要求原版触发预期错误。参考模式只从单独目录读取已锁定的上游或移植补丁。模型模式不读取参考补丁，也不固定答案路径。严格限定单实现文件，其他合理重构也可能不计分。
- 通过静态检查、Git 应用、完整基线容器行为断言和关联上游用例，才算行为通过。内置示例容器在导入库中始终标为 skipped；真实容器结果单独记录在报告 docker 字段，不把跳过当通过。校验提前下载和自批被拒、独立身份审批、导出、离线六项摘要绑定和派生快照一致，才算交付通过。
- 参考模式和未完成的远程轮次，模型成功率均为 null。六题首轮完成且均有可核对推理记录时，取交付通过题数除以六，包含 Worker 自带的一次补丁修正机会；另读 stages 判断是否经过 repair。入口认证、限流或环境阻断不能作为解题失败来计算。

## v1.1.55 · 从失败题复测到完整对照

**固定问题，不挑题。** `--matrix-model` 要求 OpenAI 官方端点、`--retry` 和全部六题。不能同时指定单题、外部补丁或选择性复测策略。模型先列出具体输入与预期结果（组合、边界、保持原行为），再按原始片段提交精确替换。每题上限仍是三次远程请求。评测只把候选验证失败类型反馈给模型，不发送独立断言、其输出或参考补丁。历史两轮与新版试验相互隔离；只有同一基线和同一模型的前两轮能进入历史对比。

**密钥来源。** 首选当前进程的 `OPENAI_API_KEY`。也可为 `oss_bench.py` 或 `oss_followup.py` 显式传入 `--key-file <路径>`，只读一个 UTF-8 或带 BOM 的 UTF-16 文件，内容是一条密钥，或一条 `OPENAI_API_KEY=...` / `OPENAI_API_KEY1=...`。多行配置、额外文字或不可解析输入都会在发送前停止，不运行文件中任何语句。文件用完由用户自行保管，脚本不持久化、不展示密钥。不要把密钥值放进命令行或源码目录。

```powershell
# 各自从头运行六题。下两条都会产生 API 费用，按需选用；每批至多 18 次。
.\.venv\Scripts\python.exe -I scripts/oss_bench.py --mode openai --retry --matrix-model gpt-4.1-mini
.\.venv\Scripts\python.exe -I scripts/oss_bench.py --mode openai --retry --matrix-model gpt-5.4
# 离线报告：用实际目录替换以下占位符，--trial 可指定 1 至 3 个新批次。
.\.venv\Scripts\python.exe -I -S scripts/oss_report.py .local/oss-bench/results/openai-FIRST --repeat .local/oss-bench/results/openai-REPEAT --trial .local/oss-bench/results/openai-MINI --trial .local/oss-bench/results/openai-REASONING --out release/oss-matrix
# 仅重放评审验包、Git 及隔离回归，不调用模型。
.\.venv\Scripts\python.exe -I -S scripts/oss_delivery.py .local/oss-bench/results/openai-COMPLETE --out release/oss-integrated.zip
```

**结果边界。** 同一题每次使用不同任务 ID。评测器把响应截断计为模型问题；没有获得完整用量回执的连接失败标为缺测，整批不出成功率。只有已经收齐六条原始记录、各自行为与交付均可判定的单批次才能进入集成。每个项目须两题都通过才导出合并补丁；脚本校验交付包来源，按两种顺序应用并比对最终文件，再在 Docker 断网重跑相关测试。集成检查不能补分，项目之间也不共用基线。报告只证明本地证据一致，不是第三方签名。

**恢复上限。** GPT-5.4 基准使用 Chat Completions 的 `max_completion_tokens`、`reasoning_effort`，规划 3,600 / low，编辑和常规修正 7,200 / medium。如果明确报告首轮编辑被截断且两次都有完整用量回执，丢弃残缺文本，用原始证据和剩余一次修正机会重新生成（low）。没有自动重发已发送的 HTTP 请求；只允许连接建立失败时重连一次。该配置仅用于此基准，普通团队任务的模型路由不变。参考：[GPT-5.4](https://developers.openai.com/api/docs/models/gpt-5.4) 与 [Chat Completions 参数](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create)。

### 截断专项复测（新任务，另计分）

已完成的 GPT-5.4 整批若有编辑响应被截断，可显式复测。要求整批可计分，原题有规划与编辑两次完整用量回执，且最终为截断，任务 ID 和来源绑定通过。不能指定任意题目或传入答案。此操作会产生新的 API 费用。报告的 `--recovery` 必须指向最后一个 `--trial` 的专项复测，不能影响原成绩。

```powershell
.\.venv\Scripts\python.exe -I scripts/oss_bench.py --mode openai --retry --matrix-model gpt-5.4 --recover-truncated .local/oss-bench/results/openai-COMPLETE
.\.venv\Scripts\python.exe -I -S scripts/oss_report.py .local/oss-bench/results/openai-FIRST --repeat .local/oss-bench/results/openai-REPEAT --trial .local/oss-bench/results/openai-COMPLETE --recovery .local/oss-bench/results/openai-RECOVERY --out release/oss-recovery
```
