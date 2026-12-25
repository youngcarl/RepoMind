# 真实模型端到端验收 · v1.1.51

这是一条**显式选择、只接受固定合成项目**的验收路径，不是团队模式下凭据失效后的备用路由。模型推理走 [Kilo Gateway 的匿名接口](https://kilo.ai/docs/gateway/authentication)，不启本地模型。数据库、浏览器和测试容器在运行脚本的机器上执行。

## 实测结果

在一次完成的验收中，`nvidia/nemotron-3.5-super-vl:free` 完成了规划、代码编辑两次请求。该次用量为 2,131 个输入、373 个输出 token；不含其他调试尝试，不是费用估算。合成任务使用不同于演示回放的规则：满 17,550 分一次性减 1,230 分，退款订单无优惠。

- 通过 HTTP 上传 Orbit Shop、预览并确认范围、重复提交同一幂等键，只生成一个任务。Worker 只向远程接口发送获准的合成内容。生成的函数和测试均来自模型；脚本按原 AST 确定替换位置，不执行回复文本。
- 修改 `shop/pricing.py` 和 `tests/test_checkout.py`。Docker 中原有 8 项和新增 4 项全部通过。再恢复原始测试，加入未发给模型的 8 项独立检查，16 项通过；两组只算 20 个不同用例。原始实现未通过独立检查。
- 追加复核：将生成测试放回旧版业务代码能检出错误；对同一补丁分别注入提前一分优惠、门槛处不给优惠、重复叠加、退款仍优惠四种错误，四个新增测试分别检出对应错误。该对照针对本次具体补丁，不代表一般检出率。
- 评审前下载返回 409，开发者自批返回 403。Chrome 使用另一临时身份做自动化审批，不是人工评审。浏览器下载包与 API 导出字节一致，派生快照与补丁应用结果一致，离线核对任务、基线、上下文、补丁、结果五项标识。离线验证器本身不运行测试。

## 从项目根目录复跑

使用 Python 3.12、Node.js 22.13+、Chrome 和运行 Linux 容器的 Docker。在 PowerShell 中：

```powershell
# 首次安装；已有项目环境和前端构建时可跳过相应行
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r api/requirements.lock
npm ci --prefix qa --ignore-scripts
npm ci --prefix web
npm run build --prefix web
docker pull postgres:17-alpine
docker pull python:3.12-slim-bookworm
$env:REPOMIND_TEST_IMAGE = 'python:3.12-slim-bookworm'

# 运行本地回归；不触发远程推理
$env:REPOMIND_VERIFY_SAMPLE = '1'
.\scripts\test-postgres.ps1 -All
npm run test --prefix web

# 只有这一步向公开模型服务发送固定合成案例，最多 3 次模型请求
.\.venv\Scripts\python.exe -I scripts/live_acceptance.py --public-sample
```

本地已有可用的等价 Python 镜像时，可将 `REPOMIND_TEST_IMAGE` 设为其完整名称。脚本用临时 PostgreSQL、回环地址、随机开发者与评审者凭据；正常退出时清理数据库容器。公开路由不需要 API 密钥，不读取工作树作为模型输入，也不支持任意业务需求或自定义仓库。输出代码仅进入隔离测试环境和交付包，不写回源仓库。

每次执行单独保存至 `.local/live-acceptance/trial-*/`。以退出码 0、`report.json` 中 `ok: true` 和 `stage: verified` 为准。`candidate.patch` 是提案，`review.zip` 是审批后的交付包。用 `python -I -S scripts/verify_handoff.py <交付包路径> --json` 离线复核，见[外部摘要绑定](handoff-check.md)。失败目录中可能只有部分产物。

匿名服务可用性和回复具有不确定性。遇到限流、无效回复、缺少 Docker 或未执行检查时，应保留失败状态；不要用回放替换远程结果。本次验证是一条合成用例，不证明所有模型或私有仓库都能通过。
