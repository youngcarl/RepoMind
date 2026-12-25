# 部署 RepoMind

**升级到 1.1.50**：先阅读[外部提案新增表、策略与回退要求](releases-1.1.md#升级前怎么验证)。API 可用 `REPOMIND_GATE_POLICY` 接收可信策略 JSON。工作区仍由登录身份决定，审批人必须与发起人分离。

[Compose](../compose.yaml) 部署三个进程：PostgreSQL 17、FastAPI 和独立的任务 Worker。API 提供打包后的 React 静态文件，浏览器只访问一个地址。构建使用 Node 24 和 Python 3.12，运行镜像中没有 Node、Docker 客户端或 Git 仓库。模型推理只走显式启用的 HTTPS 接口。

## 升级返修关联

先备份并停止旧 API、Worker，启动新版 API 创建 task_revisions 表，再启动相同版本的 Worker。保留历史审批、范围收据、仓库与任务，恢复时也要一并保留关系表。已有驳回不会自动提交。参见[返修行为](revisions.md)。

## 升级变更依据记录

停旧 Worker，备份数据库，先启动新版 API 自动建立 task_evidence_receipts，再启动同版本 Worker。历史记录不回填，已有交付包不变。详见[依据登记与复核](evidence.md)。

## 控制每日模型请求

[工作区额度配置](quota.md)默认不设上限。升级前停旧 Worker，先启动新版 API 自动建表，再用相同配置启动新版 Worker，避免新旧版本混跑。多台机器需同步系统时钟。设置为 0 只暂停远程请求，不影响回放与评审。

## 启用派生快照

备份后统一切换 API 和 UI 版本。API 首次启动创建 snapshot_derivations 表；旧审批若已有补丁摘要，可用当前基线确认，未记录补丁摘要的更早版本只保留下载。新审批增加基线版本。恢复时应同时恢复仓库、任务、审批事件和来源关系。每份新快照独立占用文件与索引空间；容量、保留期和备份策略需要按实际环境制定。见[派生步骤与边界](derived-snapshots.md)。

## 启用逐行评审

升级前停止写入、完成备份并下线旧 API，再用同一版本的 API 和前端恢复服务。API 首次启动创建 task_review_events 表；旧任务不需要数据回填。**不要让旧版 API 或回滚实例继续接受审批**，它们不了解讨论阻断条件。原有已批准任务没有补丁摘要时仍可下载，不能把旧记录解释成已完成新校验。建议在副本上先演练批准和下载，并检验[讨论阻断](discussions.md)；恢复备份时应一起恢复任务、讨论事件和任务轨迹。

## 升级范围收据版本

这是远程任务接口的破坏性变化，回放调用不变。升级前应停接任务、排空或取消旧队列、关闭旧 Worker 并备份数据。先启动新 API 创建 `task_contexts` 与 `task_pins` 表，再启动相同版本的 Worker，客户端同步接入预览和确认。旧任务缺少收据时，不能自动放宽范围重发；需重新预览、新建任务。升级旧实例前先按组织规则保存必要的历史交付包。已有外发预览的实例升级固定文件功能时无需重写旧收据；未固定时沿用原模板和摘要。详见[授权边界与升级步骤](context-scope.md)。

## 本机演示

使用 Docker 的 Linux 容器模式和支持内联 configs、--wait 的 Compose v2 或更新版本。从仓库根目录执行。**首次初始化**先复制 `.env.example` 为 `.env`（不要覆盖已有配置），使用以下命令生成一个随机值，填入 `REPOMIND_PG_PASSWORD`，并妥善保管：

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

密码会被拼入数据库 URL，只用字母、数字、下划线和短横线。不想写入文件时可以在外部环境注入相同的变量。命令行环境的同名变量会覆盖 .env。**有持久卷时切勿每次启动重新生成密码**。

```bash
docker compose config -q
docker compose up -d --build --wait
docker compose ps
curl -fsS http://127.0.0.1:8765/api/health
```

在浏览器打开 [本机工作台](http://127.0.0.1:8765/)。端口冲突可在 .env 更改 `REPOMIND_PORT`。首次构建需要可用的容器镜像、npm 和 PyPI 源。默认使用合成示例与固定补丁，无需模型密钥。演示角色可自由切换，不能作为真实身份校验；只在本机使用，勿在演示空间上传业务代码。

```bash
docker compose logs --tail=80 api worker
docker compose up -d --scale worker=2 --wait
docker compose down
```

最后一条停止服务并保留数据卷。不要把带 --volumes 的清理命令用于需要保留数据的环境。查看配置时使用 `config -q`，完整配置或容器检查结果可能包含密钥。

## 团队模式和远程推理

用独立的 Compose 项目名、数据库卷和密钥隔离演示与团队数据，例如在团队目录的 .env 中设置 `COMPOSE_PROJECT_NAME=repomind-team`，每次均使用同一项目名。不要将演示数据库当作团队数据库继续使用。

|变量|接收方|说明|
|---|---|---|
|REPOMIND_DEMO|API、Worker|设置为 0 才能开启团队身份与远程模型。|
|REPOMIND_KEYS|仅 API|单行 JSON 映射，键为随机访问令牌，值含 workspace、actor、role。|
|REPOMIND_PROVIDER|API、Worker|off（默认）、openai 或 anthropic。|
|REPOMIND_SOL_EXCERPTS|API、Worker|默认 0。两者同时设为 1 时，仅官网 OpenAI gpt-6.2-sol 团队模式可用。固定一个长文件时按符号分段，保留原有 11,000 字符单文件上限；更新配置后重新预览，不沿用旧收据。|
|REPOMIND_BASE_URL|API、Worker|固定的 HTTPS 根地址；OpenAI 兼容协议追加 /chat/completions，Anthropic 兼容协议追加 /v1/messages。|
|REPOMIND_MODEL|API、Worker|服务商实际提供的模型标识，两端必须一致。|
|REPOMIND_API_KEY|仅 Worker|模型服务凭据，不是浏览器登录密钥。|
|REPOMIND_BEARER|仅 Worker|Anthropic 兼容网关要求 Bearer 鉴权时设为 1，否则默认使用 x-api-key。|

下面的命令生成同一工作空间的 developer 和 reviewer 两把不同令牌。仅在私密终端执行，输出按 `REPOMIND_KEYS='完整JSON'` 写入 .env，或通过部署环境的密钥管理服务注入。只将每人的令牌单独交给对应用户，在登录框粘贴纯令牌。服务间调用使用 `Authorization: Bearer <令牌>`。

```bash
python -c "import json,secrets; print(json.dumps({secrets.token_urlsafe(32): dict(workspace='team-a',actor=r,role=r) for r in ('developer','reviewer')}))"
```

Studio 为内置演示空间保留名，请为团队另选工作区名。团队模式下应设置真实独立身份，不要共享角色令牌。上传前移除不应外发的源码、个人信息和凭据。远程任务会发送需求和选取的代码上下文，需使用已批准的模型端点。输入筛选不是保密保证，详见[仓库索引边界](indexing.md)。更新配置后重新执行 `docker compose up -d --wait`，不要只用 restart。变更模型配置前先排空旧任务。

## 上线前检查团队配置

在上一步生成密钥后，分别在 API 和 Worker 的运行环境执行预检。对已经构建好当前镜像的 Compose 项目，用独立的一次性容器即可；无需启动数据库、工作台或任务队列。Compose 解析配置时仍需设置 `REPOMIND_PG_PASSWORD`。

```bash
docker compose run --rm --no-deps api python -m repomind.preflight api
docker compose run --rm --no-deps worker python -m repomind.preflight worker
```

直接运行源码时，在分别注入对应环境变量的终端执行 `python -I -B -S api/repomind/preflight.py api` 或把最后一项改为 `worker`。命令只读进程环境，不自动加载 .env，不连接数据库或模型，不打印配置值。两个进程均应返回 `TEAM_PREFLIGHT_OK` 和退出码 0。预检不验证凭据有效性、网络连通性或两端的实际路由是否相同。

- 预检面向分离的团队远程模式：`REPOMIND_DEMO=0`、`REPOMIND_EMBEDDED=0`。API 持有登录令牌表，不能持有模型密钥；Worker 正好相反。演示模式不需要运行此检查。
- 每个工作区至少有一位开发者，并且每位开发者都能找到一位 actor 不同的评审人。轮换令牌不会产生新身份。此项是预检要求，不改变已有只读工作区的访问行为。
- **升级注意**：服务端只接受明确的 `REPOMIND_DEMO=0` 或 `1`（缺省为 1）。团队 API 启动时拒绝重复令牌、重复或多余的身份字段，以及超过 65,536 字符或 512 条记录的映射。系统环境变量还可能有更小的上限。
- 启用远程模型时，地址不能含查询串或片段（含末尾单独的 `?`、`#`）。模型名和模型密钥不接受首尾空白或不可打印字符，模型密钥须为 ASCII。
- 令牌须为 32–512 个非空白的可见 ASCII 字符。每条记录恰含 workspace、actor、role；前两者为 1–90 个可打印字符，允许中文和内部空格，不接受首尾空白，不自动改名。角色仅限 developer 和 reviewer。配置错误会阻止服务启动，请先更正来源再部署。不要把原始配置贴入日志或工单。

## 运行与边界

- 仅 127.0.0.1 绑定 HTTP。多用户部署需要受控的 TLS 反向代理，限制上传大小与请求速率，为事件流关闭缓冲，设置合理的读取超时。API 默认关闭访问日志，不要在代理记录 Authorization。
- 应用容器以 UID 10001 运行，根文件系统只读，/tmp 为有界内存盘。默认独立 Worker，嵌入式 Worker 关闭，未挂载 Docker socket；不执行上传仓库的代码。部署栈中的示例也只做静态验证，**跳过不是通过**。Docker 集成测试由独立 CI runner 对内置示例执行。
- 数据库仅连接内部网络；首次初始化时创建非超级用户 repomind，仅授予连接与 public 模式的使用、建表权限。管理口令随机生成，不交给应用；受控维护可使用数据库容器本地 Unix socket。应用口令只在空卷初始化时生效，更改 .env 不会改变已有数据库中的口令。生产需另行制定备份恢复、迁移和密钥轮换方案。
- API 初始化表结构后才启动 Worker。API 健康探针检查 HTTP 与数据库，Worker 探针验证数据库连接及任务表可读；后者不代表队列正常推进，仍要监控排队时长与失败事件。审批只开放补丁下载，不会写入远程仓库。
- [CI 工作流](../.github/workflows/ci.yml) 包含后端检查、临时 PostgreSQL 并发测试、内置样例容器测试、检索基准、前端测试和构建，最后在独立 runner 上启动完整演示栈进行冒烟检查。工作流不依赖真实模型密钥。
