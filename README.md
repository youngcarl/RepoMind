# RepoMind · 这份 AI 补丁，该合并吗？

**[Windows x64 安装包](https://github.com/youngcarl/RepoMind/releases/download/v1.1.67/RepoMind-Setup-1.1.67-x64.exe)**　·　[产品官网](http://193.112.179.154/repomind/)　·　[全部版本与 SHA-256](https://github.com/youngcarl/RepoMind/releases/latest)

**[打开免登录互动演示](http://193.112.179.154/repomind/demo/)**　·　[评审实验与局限](docs/sol100-v12.md)　·　[本地启动](docs/local-start.md)　·　[交付包复核](docs/handoff-check.md)

RepoMind 是一款面向开发团队的 AI 代码评审助手。它把需求定位到源码行，生成候选补丁，再用独立测试寻找反例，让评审者看到改了什么、哪些行为已验证、哪些风险仍未排除。通过评审后，可导出带证据的变更包，离线复核。

> **试一次评审**：先看补丁，决定放行或退回，再对照真实上游验证结果。在线页面是脱敏的交互回放，不上传代码、不需要密钥。也可下载后直接打开 [demo/index.html](demo/index.html)。完整工作台请按下方步骤运行。

[![免登录体验：判断这份补丁是否应该合并](docs/showcase/experience.jpg)](http://193.112.179.154/repomind/demo/)

### 从一条需求到一份可复核的交付

| 阶段 | 你能看到什么 |
| --- | --- |
| 定位与授权 | 变更涉及的原文件、引用、影响范围，以及允许发送给远程模型的片段 |
| 提案与验证 | 从真实仓库快照生成差异；区分通过、失败、未执行，不用模型的自评代替验证 |
| 人工决策 | 讨论具体代码行，退回或通过；下载补丁、说明和验证记录，离线比对 |

![工作台：源码、补丁与检查结果](docs/showcase/overview.png)

<details>
<summary>查看影响分析与人工评审界面</summary>

![影响分析](docs/showcase/impact.png)

![评审界面：审批前核对证据](docs/showcase/review.png)

</details>

### 快速体验

- **Windows 安装版**：下载 [RepoMind v1.1.67](https://github.com/youngcarl/RepoMind/releases/download/v1.1.67/RepoMind-Setup-1.1.67-x64.exe)，运行后从开始菜单打开 RepoMind。无需管理员权限，不用另装 Python 或 Node.js。安装程序尚未进行代码签名；可对照 [SHA256SUMS.txt](https://github.com/youngcarl/RepoMind/releases/download/v1.1.67/SHA256SUMS.txt) 核验文件。[构建与卸载说明](packaging/windows/README.md)
- **用自己的模型**：左栏 **模型设置** → 选择 OpenAI / DeepSeek / OpenRouter → 填密钥 → **获取模型列表** 或手填模型 ID → **测试连接** → **启用模型**。测试只发一条简短请求，可能计费。密钥只保留在本机服务内存中，服务退出或停用后清除。在线任务单独预览并确认外发范围。[设置和排错](docs/local-start.md#在界面里连接模型)

<details>
<summary>查看模型设置界面（测试数据，非真实服务商回包）</summary>

![模型列表与连接测试](docs/showcase/model-settings.jpg)

</details>


- **免安装**：双击 `demo/index.html`，无需网络。互动案例来自 v1.1.66 的固定题集。
- **完整工作台**：Python 3.12、Node.js 22.13+ 和 npm 就绪后，运行 `python scripts/start.py`。浏览器打开 [127.0.0.1:8765](http://127.0.0.1:8765/)。首次安装依赖需要网络。演示使用固定提案，检索、差异生成、检查和评审实际执行。
- **技术栈**：React 19、TypeScript、Vite、TanStack Query；FastAPI、Pydantic、LangGraph、SQLAlchemy；本地 SQLite，团队版 PostgreSQL，隔离测试使用 Docker。
- **开源许可**：本项目原创代码以 [MIT](LICENSE) 发布。第三方依赖、样例和上游代码适用其各自许可，见 [第三方声明](THIRD_PARTY_NOTICES.txt) 和 [上游样例许可](scripts/oss_cases/controls)。

### 新增：Patch Critic

在隔离的 `--critic` 评测配置中，独立评审先找反例，再复测原版和备选；只有证据相互印证、备选又不丢掉可信检查时才允许换选。14 个开源项目的 100 道固定问题上，69 题首次编辑即通过，另有 6 题经一次修复通过，24 题失败、1 题无有效评分。**75/100 是同题复测成绩，不是新题泛化保证。** 演示不连接付费推理服务。

---

## 使用手册

**v1.1.67** · [Windows 安装与模型接入](docs/local-start.md) · [官网源码](site)

**历史评测 v1.1.66** · [Patch Critic 闭环：首轮 75/100，首次编辑 69/100，历史错补丁识别 4/20](docs/sol100-v12.md) · [竞争需求与补丁复核：首轮 70/100，独立补测 5/5](docs/sol100-v11.md) · [独立测试裁判与真实行为校准：首轮 74/100，历史错补丁识别 5/20](docs/sol100-v10.md) · [跨模块契约与旧错题回放：72/100](docs/sol100-v9.md) · [独立测试 Agent、变异与差分验证：100 题首轮 70/100](docs/sol100-v8.md) · [可执行测试、并行候选与 100 题首轮对比](docs/sol100-v7.md) · [补丁筛选与 100 题同题复测](docs/sol100-v6.md) · [语义规划与 100 题首轮对比](docs/sol100-v5.md) · [推理预算与 100 题盲测](docs/sol100.md) · [同一批 50 题的首轮对照与失败复盘](docs/sol50-v2.md) · [GPT-6.2 Sol：50 道 GitHub 真实问题与失败复测](docs/sol50.md) · [OpenAI 六题实测、同模型对照与独立修复](docs/oss-results.md) · [GitHub 真实问题评测](docs/oss-benchmark.md) · [真实模型端到端验收](docs/live-acceptance.md) · [50 个迭代与升级检查](docs/releases-1.1.md) · [外部补丁送审](docs/external-ui.md) · [接入 CI](docs/change-gate.md)

已在 Cursor、Claude Code 或其他工具改完代码？选中同一基线，用 **导入补丁 → 填入示例 → 预览补丁** 体验静态风险检查、独立评审和离线复核，或[导出自己的 Git 差异](docs/external-diff.md)。来源由提交人声明，导入过程不请求模型、不运行补丁代码。

**把中文需求定位到仓库里的具体行，让模型提出修改，由程序校验，再由人决定是否采用。**

**快速了解** · [一页项目介绍（可打印）](docs/project.html) · [简历示例与两分钟演示](docs/portfolio.md) · [免安装查看评测结果](web/public/agentbench-openai.html)

![代码审查工作台：展示变更、关联源码与容器校验](docs/images/workbench.jpg)

RepoMind 针对一个具体问题：大模型可以写出看似合理的代码，但开发者还需要知道它读了什么、改了哪里、哪些检查真的跑过。这里将需求、代码快照、引用、补丁、验证和评审意见绑定到同一个任务。审批后的交付包可以用 [Python 标准库离线复核](docs/handoff-check.md)，无需解压、启动服务或执行包内代码。

**不是直接操作仓库的机器人。** 目前支持修改已有文件，不在原工作树写代码，不自动推送或发起 PR。默认演示使用固定提案，不调用模型；本机工作台与团队模式均可启用远程 API，任务需预览并确认后才外发。无本地模型、向量库或 GPU 依赖。

**[试算编辑预算](docs/rehearsal.md)** 可在授权前检查点名函数是否会被截断。用同一批候选文件比较最多 720 种顺序，标出哪些文件会挤占窗口，并[提前识别转义后可能超限的编辑请求](docs/payload.md)。试算不替模型做决定。实际超限时可查看[哪一步被拦截、超出多少、此前登记过几次](docs/budget-stop.md)，再[带回排除项和固定文件，调整范围新建](docs/rescope.md)。

**运行观测** 可以筛选仓库和时间窗，对照排队、执行、模型与评审耗时，点击失败任务查看诊断，或下载不含任务标识的离线报告。[查看合成样本演示](docs/insights.md)

**想亲自审一次 Agent 的补丁？** 默认演示工作区点 **[评审挑战](docs/decision-lab.md)**。先选择放行或退回，再查看容器隐藏用例、对照补丁和逐次修正轨迹。5 个合成案例，无需推理密钥，答题不会触发真实审批。

**想先看系统怎样发现错误？** 打开[离线 Agent 验收台](web/public/agentbench-openai.html)，或进入演示工作区的 **使用指南 → 查看 Agent 验收报告**。5 份故意写错的补丁都通过了静态检查和仓库已有测试，却各被一条隐藏用例识别。这里用固定 HTTP 响应检验工作流，不是模型正确率。[实验方法与复现](docs/agent-benchmark.md)

团队部署前可分别[离线检查 API 与 Worker 配置](docs/deployment.md#上线前检查团队配置)，确认登录令牌和模型密钥分离、每位开发者都有独立评审人。

## 先跑起来

**源码和 ZIP 版**：Windows，使用 Python 3.12。解压发布包后双击 **RepoMind.cmd**，或在项目根目录运行：

```powershell
python scripts/start.py
```

首次启动自动建立项目内的 .venv、联网安装锁定的 Python 依赖，并打开 [本机工作台](http://127.0.0.1:8765/)。发布包带有前端产物；从 Git 克隆运行则需要 Node.js 22.13+ 和 npm。停止用 Ctrl+C。可加 `--no-browser`、`--port 8766` 或 `--rebuild`。本机数据默认在 .local/repomind.db；该目录不进 Git 或发布包。使用自定义包源、需要离线安装或端口被占用时，见[本地启动与故障恢复](docs/local-start.md)。

1. 打开示例任务，看 `shop/pricing.py` 中的金额单位、阈值和退款判断。
2. 点击 **代码上下文** 跳到原文；在 **运行轨迹** 区分规则回放和远程模型调用。按 Ctrl + K 搜索 `discount_for`，打开[检索诊断](docs/ranking.md)比较基础模式，查看哪些测试文件是依赖关系带入的。也可输入 `discountfor`，切到[标识符增强](docs/identifier.md)，看它如何定位 `discount_for`；[离线实验报告](web/public/identifier-lab.html)含逐题结果和失败样本。
3. 点击 **新建任务 → 开始回放**。这是固定的满减需求；检索、生成差异、校验、入库、审批和下载均执行真实代码。
4. 通过左下角身份菜单切换为评审人，可先在新增的门槛常量旁[提出逐行讨论](docs/discussions.md)，由发起人答复、评审人确认解决。点击 **评审变更**，复核检查结果、写下意见并通过；下载交付包。内含 `source/`、`change.patch`、`PR.md` 和 `verification.json`。
5. 想在上次结果上继续？切回发起任务的开发者，选择 **生成新快照**。可[查看来源和对比新旧版本](docs/derived-snapshots.md)，不会修改原快照。
6. 在任务详情展开 **离线复核**，复制命令，在可信 RepoMind 根目录执行。命令会比对审批页上的任务、基线和补丁标识，而非仅相信下载件。复核通过不是签名证明，也不替代 CI。可先[试用合成样例](docs/handoff-check.md)。
7. 确认来源可信且检查代码后，如需手动应用补丁，在新解压目录中验证并应用：

```bash
cd source
git apply --check ../change.patch
git apply ../change.patch
```

未启用隔离验证时，容器测试会显示「跳过」。在有 Docker 的电脑上，可在启动**之前**显式启用内置示例的隔离测试；已有任务不会重写历史结果，请新建回放。

```powershell
docker pull python:3.12-slim-bookworm
$env:REPOMIND_VERIFY_SAMPLE='1'
python scripts/start.py --no-browser
```

## 需求里写了函数名，模型就能看到实现吗？

在团队工作区预览后点[检查上下文盲点](docs/context-coverage.md)。系统按本次允许范围区分同名文件和函数，逐项显示规划片段与固定编辑窗口的覆盖程度。可手动固定遗漏文件；范围变了就要重新预览并确认，不自动扩大授权。

## 多一个星号，为什么两个调用都坏了？

把 `quote(order)` 改为 `quote(*, order)`，导入关系没变，但两个位置调用都需要调整。打开 **代码变更 → 调用兼容性**，从签名差异直接查看基准调用行。[核对 11 个内置变更与容器结果](docs/call-impact.md)。

## 测试都通过了，为什么还要审测试？

把退款金额改成与自己比较，原有 8 项测试仍然通过。打开 **代码变更 → 测试变更审查**，对照每个用例修改前后的断言与位置。[查看 11 项对照实验](docs/test-changes.md)，包括 4 个静态检查和容器测试均通过、仍被标记的样本。

## 任务取消了，还能查到准备发送的代码吗？

远程任务停止执行后，打开 **运行轨迹 → 核对请求范围**。即使没有生成补丁，也能逐次核对规划、编辑、修正的事件号、原文位置和摘要，并区分没有请求与旧记录缺失。[看两个失败案例](docs/attempts.md)。登记不证明送达或计费。

## 核对 Agent 修改代码的依据

打开 **代码变更 → 变更依据**，按差异区块查看检索片段和编辑原文分别覆盖了哪些位置，再按行列和摘要回查源文件。固定文件、预算截断、修正和旧任务缺失分别标明。[查看回放示例与远程请求登记口径](docs/evidence.md)。

在变更依据中点[核对需求引用](docs/references.md)，可从需求点名的函数查到规划、编辑和修正分别覆盖了哪些原文，并跳转到真正改动它的差异区块。仅在附近出现的上下文不算改动。

## 在评审时定位影响范围

想知道 **接受这份补丁会不会引入循环**？在代码差异上方点 **[检查提案依赖](docs/proposal.md)**。无需批准或生成子快照，就能从新增循环定位到该改动，或回到基线核对已移除的导入。

点击 **影响分析**，选择变更文件，看哪些文件引用它、它直接依赖什么，以及应该优先复核哪些测试。点击路径节点可回到基线源码。无需远程推理，也可在仓库浏览页单独分析一个文件。这里展示的是[静态导入关系](docs/impact.md)，不是运行时调用记录。

![计价模块的导入关系与复核候选](docs/images/impact.jpg)

## 比较两个代码版本

从侧栏进入 **快照对比**，首次演示可点「载入示例对比」。选择基准和目标，筛选修改、新增、删除与重命名，查看两侧依赖、候选回归测试和按需加载的文件差异。下载报告包含无脚本 HTML、Markdown 和 JSON，不包含源码正文。也可[仅用 Python 标准库在离线环境比较两个 ZIP](docs/comparison.md)。

点[检查依赖变化](docs/dependency-delta.md)，区分新增的导入、真正形成互达关系的文件对，以及被解除的循环。可用 `python -I -S scripts/dependency_sample.py` 生成一对 Python / TypeScript 合成快照，复现改名、闭环与断环。

![快照对比工作台](docs/images/comparison.jpg)

## 一周前的代码讨论怎么找？

打开[评审收件箱](docs/inbox.md)，按全工作区或当前快照查看自己的待办。开发者可直接回复讨论、查看驳回意见；独立评审人可定位已答复的讨论或复核待审提案。即使任务和仓库都不在最近 100 条中，仍能从待办进入详情。

## 被驳回的提案如何返修？

团队远程任务的原发起人可以从驳回记录改写需求，重新预览和授权，创建独立提案。评审意见不自动外发。点击 **对比返修**，查看前后保留、修改、新增和移除的改动；两个提案始终共享原始基线。[查看返修示例、幂等和权限规则](docs/revisions.md)。

## 评审后目标分支又有了提交？

在已批准任务上选择 **跨快照试应用**，检查原改动在另一份快照中是否能逐区块定位。只有全部通过才展示相对于新版本计算的差异；不写入目标，不沿用旧审批。[用自带的分支漂移案例复现，或从 CI 离线试算](docs/transplant.md)。

## 用自己的仓库和模型

**为什么模型返回了 JSON 却没生成补丁？** 若响应明确标记截断、拒绝或工具请求，任务会在当前阶段停止。查看[终止阶段、用量与 54 项模拟协议检查](docs/provider-replies.md)，可用 `python -I scripts/check_replies.py` 离线复验。

- **只检索**：导入 UTF-8 源码 ZIP。可用 `python scripts/snapshot.py "D:\path\to\repo" .local\snapshot.zip` 导出指定 Git 仓库 HEAD 的已跟踪源码；不含工作区未提交修改。审阅内容后再上传。上限 8 MiB 压缩包、300 个候选文件、2 MiB 累计源码。参见[索引与筛选规则](docs/indexing.md)。
- **外部提案**：相对已导入快照的 Git 差异，最多 4 个已有文件、64 KiB。可按服务器策略拦截或送审，不占用模型额度。
- **远程模型任务**：按[团队部署说明](docs/deployment.md)设置两个身份和模型。开发者选择仓库、填写需求、按目录或文件排除内容，也可[固定最多两个容易漏掉的文件](docs/context-scope.md#固定关注文件)，展开查看为编辑保留的具体原文，经[外发预览](docs/context-scope.md)确认后提交；评审人独立登录复核。管理员启用后，规划请求会包含需求、最多 100 个候选路径、其中的依赖与测试提示及 8 段检索片段；编辑请求最多包含 6 个文件的有界上下文，不是仅发送向量。排除只限制模型读取的文件，其他文件可能仍引用这些内容；本地交付包保留完整基线。
- **按工作区控制调用量**：设置 `REPOMIND_DAILY_CALLS` 和可选的 `REPOMIND_WORKSPACE_LIMITS`，在每次远程请求前原子扣减。规划、编辑和修正分开计数，演示与外发预览不计。见[工作区额度、升级与故障判断](docs/quota.md)。启用额度时通过团队工作台联调。
- **无业务数据的联调**：运行 `python scripts/sample.py` 生成 `release/orbit-shop.zip`。在已配置团队模式与模型环境变量的终端，执行 `.venv\Scripts\python.exe scripts/sample.py --live` 可实际发送合成案例（最多 3 次请求，可能计费）；不写入目标仓库。脚本读取进程环境，不自动载入 Compose 的 .env。
- **服务端能力**：OpenAI 兼容 Chat Completions / Anthropic 兼容 Messages，结构化返回值由 Pydantic 校验。演示空间禁止触发付费推理。未取得成功的真实 API 响应前，不将离线样例视为模型能力证明。

## 工程设计

[工作台按需加载与故障恢复](docs/delivery.md)：实测首屏 JS 从 499,747 B 降至 421,514 B；含全功能访问成本、发布检查以及移动端断网恢复演示。

```mermaid
flowchart LR
    UI[React 评审工作台] --> API[FastAPI · 工作区 / 角色]
    API --> SNAP[不可变快照 · AST / BM25 / 依赖边]
    API --> DB[(PostgreSQL 任务与事件)]
    DB -->|领取任务与租约| G[LangGraph Worker]
    G --> S[证据检索]
    S --> P[规划选文件]
    P --> D[生成精确替换]
    P -.已启用模型.-> L[远程模型 API]
    D -.已启用模型.-> L
    D --> V[匹配与校验]
    V -->|最多纠正一次| D
    V -->|状态和过程事件| DB
    API -->|SSE| UI
    UI --> R[独立评审与补丁下载]
    R -->|发起人确认| S[派生只读快照]
    S -->|事务写入来源与索引| DB
```

| 组件 | 实现与取舍 |
| --- | --- |
| 仓库索引 | Python AST、JS/TS 轻量解析、BM25、依赖邻域扩展。每条引用保留文件与行号；没有推理服务也能测检索。 |
| Agent 编排 | LangGraph 状态图。规划和编辑使用独立结构化协议，模型无终端、文件系统或发布权限。一次验证失败允许一次重新提案。 |
| 任务可靠性 | SQLAlchemy 2、PostgreSQL 行锁与 SKIP LOCKED、幂等键与租约。支持发起人取消、失败诊断与单后继重试；旧 Worker 无法覆盖终态。开箱演示用 SQLite WAL。 |
| 校验 | 对原始快照做唯一锚点替换，检查越界、重叠、语法、部分风险信号和测试删除；仅合成样例可选择无网络 Docker 测试。 |
| 评审 | 服务端租户隔离与审批条件写入；审批解锁官方导出，不等同于防止有读取权限的用户复制 diff。 |
| Web | React、TypeScript、TanStack Query、Vite。SSE 展示调用事件，失联时降级；不展示或存储模型内部推理。 |

更多：[逐行评审与审批条件](docs/discussions.md) · [观测指标与统计口径](docs/insights.md) · [外发范围与授权收据](docs/context-scope.md) · [取消与手动重试](docs/lifecycle.md) · [验收记录](docs/validation.md) · [架构取舍](docs/architecture.md) · [验证边界](docs/verification.md) · [检索消融报告](web/public/retrieval-lab.html) · [检索评测](docs/retrieval-eval.md) · [接口契约](docs/contract.md) · [部署](docs/deployment.md) · [简历与演示](docs/portfolio.md)

## 复现测试

```powershell
# 在根目录，已用 start.py 安装依赖
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe scripts/eval_retrieval.py --json
.venv\Scripts\python.exe scripts/eval_ranking.py --out-dir release
.venv\Scripts\python.exe scripts/eval_identifier.py --out-dir release --repeat 10
.venv\Scripts\python.exe scripts/check_ranking.py
.venv\Scripts\python.exe scripts/eval_agent.py --adapter anthropic --out-dir release
.venv\Scripts\ruff.exe check api scripts
.venv\Scripts\ruff.exe format --check api scripts
cd web
npm ci
npm test
npm run build
cd ..\qa
npm ci
cd ..
.venv\Scripts\python.exe scripts/browser_qa.py
.venv\Scripts\python.exe scripts/navigation_qa.py
.venv\Scripts\python.exe scripts/lifecycle_qa.py
.venv\Scripts\python.exe scripts/insights_qa.py
.venv\Scripts\python.exe scripts/discussions_qa.py
.venv\Scripts\python.exe scripts/inbox_qa.py
.venv\Scripts\python.exe scripts/snapshots_qa.py
.venv\Scripts\python.exe scripts/pins_qa.py
.venv\Scripts\python.exe scripts/coverage_qa.py
.venv\Scripts\python.exe scripts/quota_qa.py
.venv\Scripts\python.exe scripts/transplant_qa.py
.venv\Scripts\python.exe scripts/evidence_qa.py
.venv\Scripts\python.exe scripts/attempts_qa.py
.venv\Scripts\python.exe -I scripts/check_test_changes.py
.venv\Scripts\python.exe scripts/test_changes_qa.py
.venv\Scripts\python.exe -I scripts/check_call_impact.py
.venv\Scripts\python.exe scripts/call_impact_qa.py
.venv\Scripts\python.exe scripts/revision_qa.py
.venv\Scripts\python.exe scripts/ranking_qa.py
.venv\Scripts\python.exe scripts/identifier_qa.py
```

浏览器验收默认使用已安装的 Chrome，在随机本地端口和临时数据库中执行，不触碰个人浏览器配置。没有 Docker、临时 PostgreSQL 时，相应集成用例默认跳过。完整运行：

```powershell
docker pull postgres:17-alpine
docker pull python:3.12-slim-bookworm
$env:REPOMIND_VERIFY_SAMPLE='1'
pwsh -NoProfile -File scripts/test-postgres.ps1 -All
.venv\Scripts\python.exe scripts/eval_agent.py --oracle --out-dir release
node qa/agentbench.cjs release/agentbench-openai.html .local/browser/agentbench

# 可选：用临时 Compose 项目验证取消、重试、独立 Worker 与交付。
docker build -t repomind-qa:local .
pwsh -NoProfile -File scripts/test-compose.ps1
```

**边界**：这是可运行的作品集项目，不是已上线的企业系统。导入的任意仓库仅做静态校验；JS/TS 依赖为近似解析。静态检查和人工评审不能代替目标项目 CI。数据库保存明文快照；生产落地还需要完善密钥托管、组织 SSO、数据保留与加密、数据库迁移和运维监控。
