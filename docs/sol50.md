# RepoMind 1.1.56 · GPT-6.2 Sol 的 50 道真实仓库问题

## 结果

**首轮完整交付 34/50（68%），复测新增 6/16（37.5%），两轮去重 40/50（80%）。** 两个批次均没有缺测项。

| 项目 | 首轮交付 | 仅复测未交付题 | 两轮去重 |
|---|---:|---:|---:|
| SymPy | 17/26 | 3/9 | 20/26 |
| Sphinx | 10/15 | 2/5 | 12/15 |
| Flask | 4/5 | 0/1 | 4/5 |
| Requests | 3/4 | 1/1 | 4/4 |

首轮有 31 题未用内部修正直接交付，3 题在一次内部修正后交付。首轮定位器选中的第一个实现文件与上游改动一致 43/50，词法检索首位一致 18/50；排除题面写明目标完整路径的 3 题后，定位器首位命中 40/47。文件命中不等于解题成功。

这里的成功是「这次任务产出的补丁满足所选测试，并能走完 RepoMind 交付流程」。首轮每题有一次定位、一次规划、一次编辑，允许根据校验结果在任务内修正一次。复测只跑首轮未交付的题：**不是第二次独立的全样本实验，不能把累计结果当作首轮成功率，也无法据此估算策略的因果收益。**

- 首轮未交付：11 题行为不符、5 题结构化响应不合格。复测新增：[SymPy #24539](https://github.com/sympy/sympy/pull/24539)、[#23262](https://github.com/sympy/sympy/pull/23262)、[#20590](https://github.com/sympy/sympy/pull/20590)、[Sphinx #7910](https://github.com/sphinx-doc/sphinx/pull/7910)、[#9180](https://github.com/sphinx-doc/sphinx/pull/9180)、[Requests #1142](https://github.com/psf/requests/pull/1142)。
- 复测后 7 题仍未达到目标行为：Flask #4045、SymPy #21596、#20916、#24909、#21627、#19713、Sphinx #10325。另 3 题编辑无效：SymPy #21612、Sphinx #7757、#7748。没有将人工补丁、参考补丁或未通过流程的代码算入交付。
- 两轮 223 次计分请求均有模型用量回执，合计输入 1,108,840、输出 61,492 tokens。仅统计 50 个任务及其 16 个复测任务（含定位），不含前置协议小样，不作为账单。
- 有独立补测覆盖的 37 份交付补丁在共 172 项额外回归上全部通过；SymPy #24443、Sphinx #9367 与 #8035 没有健康补测组，不计补测通过。
- 产品自身回归：后端 2,578 项、前端 368 项通过。随附交付物分为项目源码与前端构建包、HTML/JSON 统计、含 40 份 review.zip 的证据包和仅包含复现实验输入的题包。

## 问题从哪里来

- [SymPy](https://github.com/sympy/sympy)、[Sphinx](https://github.com/sphinx-doc/sphinx)、[Flask](https://github.com/pallets/flask) 和 [Requests](https://github.com/psf/requests) 的 50 个历史 PR，49 个不同基线提交，原六题所用的 Django、CPython 和 pytest 全部排除。每项的 PR 链接、原题、基线、测试名和内容摘要见报告或题包中的 manifest。
- 来源为 [SWE-bench](https://github.com/SWE-bench/SWE-bench) 的[测试集](https://huggingface.co/datasets/princeton-nlp/SWE-bench/tree/e48e2bd1e9fecd5bbd641e9414ac59da9f2e69f6)，按实例标识和 [Verified](https://huggingface.co/datasets/princeton-nlp/SWE-bench_Verified/tree/c104f840cc67f8b6eec6f759ebc8b2693d585d4a) 取交集，31 项属于 Verified，另 19 项来自原集。源代码以 GitHub 对应提交的 ZIP 为准。取能在当前隔离环境复现、有公开回归测试、单个 Python 实现文件可修复且适合上下文限制的问题；部分题面缩短。不是随机抽样，不代表通用仓库修复率或官方榜单，未排除模型训练期接触过公开问题的可能。
- **先校验、再冻结、最后请求模型**。原始提交使用上游测试补丁后恰好 53 项失败、117 项通过；同一环境叠加上游修复后 170 项全过。固定清单之后不再换题。参考修复仅用于控制组，上游修改的文件路径用于筛选和事后定位命中率统计，不提供给定位器。公开题面本身可能点名文件、方法或提供示例，报告另列排除明示完整目标路径的命中数。
- 每题从真实提交筛选源文件，测试目录与评分元数据不参与模型选路。定位器只读原问题、通过筛选的路径及符号名。编辑器基于选中代码片段生成精确替换；不读测试补丁、参考修复或容器输出。首次运行 JSON 模式、低推理强度；[GPT-6.2 Sol](https://developers.openai.com/api/docs/models/gpt-6.2-sol) 为唯一模型，指定 `https://api.openai.com/v1/chat/completions`、关闭存储、忽略系统代理且禁止重定向。来源身份检查、探路与协议小样不计题目用量。机器只运行应用、源码检索、测试容器和浏览器，不加载推理模型。
- 候选补丁必须在原版源码上通过 Git 应用与隔离容器检查才允许进入审批。修正只看到失败类别，不会拿到预期值、隐藏测试或测试输出。验证通过后从原始提交再跑同组节点，不把这一次称作独立留出测试。Docker 使用只读输入、禁网、非特权用户和资源上限；兼容旧项目所需的依赖与启动脚本固定在题包。完整交付还校验自审拦截、独立评审账号 Chrome 自动审批、下载与离线验包、派生快照。不是人审、上游合并或整个项目 CI 通过。
- 补充回归在首轮进行期间单独锁定，不参与模型修正或挑选复测题。排除同一仓库已用于主评分的所有节点，在相同测试文件按题号和节点名的固定摘要排序取至多 5 项。锁定 214 个新节点；45 题 209 项在原版通过，4 题无合适节点，Sphinx #9367 的 5 项未能收集齐。只对已交付且有健康对照的补丁统计；缺失不算通过。

## 从失败中改了什么

1. **无效结构化输出**：复测由 JSON 模式改为由 Pydantic 契约生成的严格 JSON Schema，返回后依旧严格解析、验证用量、模型 ID、文件路径与替换锚点。普通团队任务使用官网 Sol 时也启用新协议；普通任务、首轮与复测的上下文标识分离。
2. **选错实现层**：扩大符号索引；优先定位具体方法，遇重名时用所属类消歧。关键方法能落在真实索引块时，规划证据和编辑窗口同步调整。无明确锚点时为备选文件保留窗口。若先前连续两次行为测试未通过，复测仅将上一次实际修改的文件名作为负面线索，须与候选补丁摘要匹配，且已在本次源文件清单中。
3. **区分没修好和没测成**：节点丢失、收集或环境故障、跳过不再作为普通断言失败；认证、限流等中断保留未测占位，不缩小分母。离线报告拒绝重复任务、改题重跑、被换过的补丁和交付包。

## 复现

使用 Python 3.12、Git、Node.js、Chrome、Docker Desktop 的 Linux 容器。按 [本地启动](local-start.md) 准备项目的 .venv 及 Web 构建，运行 `npm --prefix qa ci`。Docker 需预先准备 `postgres:17-alpine` 和 Python 测试镜像。已发布的题包只含锁定输入，不含模型、密钥、模型响应或控制组实现补丁。

在**新的**项目副本根目录中执行。先验题包，再解压到不存在 .local/oss50 的空白副本；已持有这些文件时直接 check-tree。首轮和复测会产生 API 费用，密钥通过进程环境 `OPENAI_API_KEY` 或受保护的 `--key-file` 路径提供，不作为命令行明文参数。

```powershell
$py = '.venv\Scripts\python.exe'
$fixtures = 'release\RepoMind-v1.1.56-Sol50-Fixtures.zip'
& $py -I -S scripts/oss50_bundle.py verify $fixtures
if ($LASTEXITCODE -ne 0 -or (Test-Path .local/oss50)) { throw 'Check fixture or use a fresh checkout' }
& $py -I -S -m zipfile -e $fixtures .
& $py -I -S scripts/oss50_bundle.py check-tree .
if ($LASTEXITCODE -ne 0) { throw 'Fixture verification failed' }
$env:REPOMIND_TEST_IMAGE = 'python:3.12-slim-bookworm'
& $py -I -u scripts/oss50_run.py --manifest .local/oss50/manifest.json --workers 3
# 只使用本次控制台输出的目录名
$first = '.local/oss50/runs/first-XXXXXXXX'
& $py -I -u scripts/oss50_run.py --retry $first --workers 3
$retry = '.local/oss50/runs/retry-XXXXXXXX'
& $py -I scripts/oss50_holdout.py run $first --retry $retry --workers 1
& $py -I -S scripts/oss50_report.py $first --retry $retry --holdout .local/oss50/holdout --out release/rechecked
```

仅重建本次报告不需要模型或 Docker：把证据 ZIP 解压到空目录，直接打开 index.html，或执行以下命令复核已保存的主评分和交付包（不是重新执行测试）。重新请求模型的结果可能不同。

```powershell
& $py -I -S scripts/oss50_report.py .\evidence\first --retry .\evidence\retry --out release\offline
```
