# 本地启动与故障恢复

使用 Python 3.12。发布包包含构建后的网页；它不包含 Python 解释器、依赖或用户数据。在项目根目录运行：

```powershell
python scripts/start.py
```

首次运行默认在项目内创建 `.venv`，按[锁定文件](../api/requirements.lock)安装依赖。正常启动后才显示本机地址并打开浏览器。想自己选择浏览器，使用 `python scripts/start.py --no-browser`。按 Ctrl+C 停止。

## 如果启动失败

| 提示或现象 | 如何处理 |
| --- | --- |
| Cannot listen | 端口不可用。换用 `python scripts/start.py --port 8766`；不会向原端口发送探测请求。 |
| Custom pip configuration detected | 按下面的命令使用自己的包源安装。自动安装不会将自定义包源静默换为公共源。 |
| Project pip install failed | 检查包源、网络和 Python 版本。也可以用下面的手动安装命令查看 pip 的具体报错。 |
| Invalid project environment / Project interpreter check failed | 检查 `.venv` 是否由本项目创建，是否允许写入。环境迁移后建议在新目录重建虚拟环境。 |
| 缺少前端文件 | 重新解压完整发布包，或在源码目录用 Node.js 22.13+ 和 npm 构建。 |

企业包源或离线介质可按以下方式准备环境。虚拟环境已创建时跳过第一行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r api/requirements.lock
python scripts/start.py --no-browser
```

完全离线安装时把第二行换为 `.\.venv\Scripts\python.exe -m pip install --no-index --find-links .\wheels -r api/requirements.lock`，预先备好与操作系统和解释器匹配的 wheel 文件。不要把包源凭据写入项目。已安装好依赖时无需 `--rebuild`；这个选项还会重新构建前端。

## 为什么要重新核对环境？

- 一份仍然存在的 `.local/python-ready` 只记录锁文件摘要，无法证明虚拟环境还在。启动器用项目解释器读取环境内的发行包元数据，核对版本；依赖完整时能修复缺失或损坏的标记，不需要再次安装。它不是对每个依赖文件做完整性鉴定。
- 端口检查只尝试在回环地址绑定。服务进程重新绑定并持有同一个监听套接字，等应用初始化和服务器启动完成才发布地址。就算准备依赖期间端口被另一程序占用，也不会打开那一程序的页面。
- 本地演示数据默认在 `.local/repomind.db`，与虚拟环境分开。换目录前先停止服务并备份数据，不要把数据库当成缓存清理。团队部署见[部署说明](deployment.md)。

复验：`python -m pytest -q api/tests/test_launch_env.py api/tests/test_local_start.py`。测试在临时目录检查安装决策，在回环端口验证成功启动、端口冲突和初始化失败；不会打开实际浏览器。
