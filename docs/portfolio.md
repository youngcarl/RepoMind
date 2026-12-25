# RepoMind · 简历与面试演示

[一页作品介绍，支持 A4 打印](project.html) · [离线验收报告](../web/public/agentbench-openai.html) · [启动说明](local-start.md)

## 可放进简历的三条经历

**RepoMind｜可追溯的代码变更 Agent · 个人项目（AI 辅助开发）**

Python 3.12 / FastAPI / LangGraph / PostgreSQL / SQLAlchemy / React / TypeScript / Docker

- 构建中文需求到代码补丁的研发工作台，结合 AST、BM25 与依赖图定位代码并返回文件和行号。在 4 个合成仓库的 16 道中文检索题上，首位命中率 75%，宏平均 Recall@3 为 81.25%。
- 用 LangGraph 编排文件选择、精确替换、校验和单次修正。按源码区间关联模型请求与补丁，支持逐行讨论、独立审批及补丁与 PR 草稿导出。
- 基于 PostgreSQL 实现任务租约、提交幂等与并发评审控制。集成测试中，16 次提交只生成 8 个唯一任务，6 个请求同时评审同一任务，仅 1 个写入成功。

**一行版**：基于 FastAPI、LangGraph 和 React 开发代码变更 Agent，支持带行号的代码检索、可追溯编辑与人工评审交付；16 道合成检索题宏平均 Recall@3 为 81.25%。

默认演示使用固定提案。另有一次[真实模型端到端验收](live-acceptance.md)：在合成仓库上，远程模型生成业务补丁和 4 项测试，经 Docker、独立用例和 Chrome 自动化审批后导出。以上不是线上客户数据。

## 指标是怎么算的？

|简历上的数字|复核方法|不能推出什么|
|---|---|---|
|[检索 75% / 81.25%](retrieval-eval.md)|12 题首位命中；邮件投递题的两个目标排第 2、3；另 3 题没有命中。逐题算前三名覆盖的目标比例后平均。|不能代表大仓库效果；3 道漏召回题暴露了中文意图与英文标识符缺少共词的问题。|
|[每种协议 30/30 符合预期](agent-benchmark.md)|5 个合成项目 × 6 种固定响应。每组含 15 次预期失败；评测确认错误被正确处理。|不是模型生成正确率。5 个刻意构造的错误都通过了已有测试，隐藏用例才发现问题。|
|[16 次提交、6 路评审](../api/tests/test_postgres.py)|8 个幂等键各发 2 次；同一任务上 6 个并发评审收到 1 个 200、5 个 409。|验证同一任务的状态竞争，不是吞吐量或大规模压力测试。|

从项目根目录执行。前三条命令使用本项目的 Python 依赖和 Git，不需模型密钥；最后一条另需 Docker、已缓存的 PostgreSQL 17 Alpine 镜像及 PowerShell 7。

```powershell
.venv\Scripts\python.exe -I scripts/eval_retrieval.py --json
.venv\Scripts\python.exe -I scripts/eval_agent.py --out-dir .local/interview
.venv\Scripts\python.exe -I scripts/eval_agent.py --adapter anthropic --out-dir .local/interview
pwsh -NoProfile -File scripts/test-postgres.ps1
```

第二、三条分别复现两类固定协议流程。要单独核对隐藏用例，见[容器评测条件](agent-benchmark.md)。只有受控的内置代码进入这组容器，不执行用户上传的仓库。

## 两分钟现场演示

|时间|屏幕操作|讲解重点|
|---|---|---|
|0:00–0:30|先打开[离线报告](../web/public/agentbench-openai.html)，在矩阵中查看第一题「近似错误」。|读数 9、8、9，上限 8，连续两次严格超限才告警。多写了一个等号，3 个已有测试却都没发现第二次读数就会误报。|
|0:30–1:00|在演示工作台按 Ctrl + K 搜索 `discount_for`，查看基线计价函数，再从左侧「最近任务」回到代码变更。|这是另一份样例。金额单位是分，满 20,000 分才减 2,000 分。可对照回放使用的原文和实际改动。|
|1:00–1:35|查看「运行轨迹」，点「评审变更」→「切换为评审人」，核对检查项。|说明此次是固定回放。未启用容器验证时界面标记「跳过」，不能当作测试已通过。团队模式下发起人不能自批。|
|1:35–2:00|填写评审意见，点「通过」→「确认通过」→「下载交付包」，展示 `change.patch` 和 `verification.json`。|补丁与审批记录可以[独立核对](handoff-check.md)，原仓库不被写入；交付一致性不等于业务正确性。|

演示前先以开发者身份选择「新建任务 → 开始回放」，等任务进入待评审。只看效果时，可直接打开离线报告，不必启动服务。

## 按应聘岗位选择一道追问

**AI 应用：需求写到函数名，模型就读到实现了吗？**

检索命中和进入编辑请求是两件事。系统用允许范围重建索引，预览时检查函数源码区间是否被截断；执行时按请求分别记录出处。固定文件会消耗其他文件的预算，不能保证模型一定采纳。[上下文盲点](context-coverage.md) · [预算试算](rehearsal.md) · [变更依据](evidence.md)

**后端：超时的 Worker 返回结果，能覆盖新状态吗？**

领取任务时跳过已锁定行；提交时还要校验租约和过期时间。取消撤销租约，已发出的请求不会因此被撤回。任务重试需独立授权，状态与事件在同一事务更新。[任务生命周期](lifecycle.md) · [调用额度](quota.md) · [请求登记](attempts.md)

**研发平台：为什么不直接让模型输出整份文件？**

整文件覆盖容易夹带无关变更。提案中的原文锚点必须在基准快照中唯一命中，改动不能重叠；最终差异由程序计算。代价是模板重复时需要更长的锚点。评审时还要看测试是否被削弱、调用参数是否兼容。[测试审查](test-changes.md) · [调用检查](call-impact.md)

**前端：切换页面时如何避免旧请求和失焦？**

查询键绑定仓库与任务，避免把旧任务内容放进当前详情。浏览器关闭弹窗时优先恢复原焦点；断点切换使按钮隐藏时回到可见的侧栏开关，不抢新页面或其他弹窗的焦点。[实际 Chrome 验证](../qa/navigation.cjs) · [按需加载与错误恢复](delivery.md)

## 导出单页项目介绍

解压后用浏览器打开 [project.html](project.html)，可以直接打印。页面本身不需要服务、网络或第三方脚本。浏览器中的报告与文档链接依赖压缩包内的相对路径；单独发送时建议用 PDF。

如需复核，先安装项目 Python 依赖；自动化打印另需 Chrome、Node.js 和 `qa` 目录中的依赖。从项目根目录运行：

```powershell
.venv\Scripts\python.exe -I scripts/check_portfolio.py
node qa/project.cjs
node qa/project.cjs --pdf
```

第一条核对检索与样例数据。后两条二选一：只验页面，或验收通过后导出 `release/RepoMind-project.pdf`。导出文件用于打印，不含可点击的本机路径。

## 从项目里找证据

- [LangGraph 编排](../api/repomind/flow.py) · [补丁校验与隔离运行](../api/repomind/sandbox.py) · [并发与租约](../api/repomind/store.py)
- [浏览器验收](../qa/workbench.cjs) · [移动端截图](images/mobile.jpg) · [任务轨迹](images/timeline.jpg)
- [工程取舍](architecture.md) · [部署与模型配置](deployment.md) · [验证边界](verification.md)
