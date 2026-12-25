# RepoMind Windows x64

## 安装与使用

下载发布页的 `RepoMind-Setup-1.1.67-x64.exe` 并运行。安装器只为当前用户安装，默认放在
`%LOCALAPPDATA%\Programs\RepoMind`，无需管理员权限、Python、Node.js 或 Docker。
从开始菜单打开 **RepoMind** 后，控制窗口会启动本地服务，待服务就绪再打开默认浏览器。
关闭网页不会停止服务；在控制窗口点 **退出 RepoMind** 或点右上角关闭按钮即可停止。

- 默认只监听 `http://127.0.0.1:8765/`。如果端口被占用，先退出冲突程序，或在 PowerShell 中运行
  `& "$env:LOCALAPPDATA\Programs\RepoMind\RepoMind.exe" --port 8876`。附加 `--no-browser` 可不自动打开网页。
- 启动器不会读取团队部署配置。演示无需联网；需要远程推理时，在工作台中打开 **模型设置**。
  模型密钥只在本机服务进程中保留。关闭服务后需要重新填写。
- 工作区数据库位于 `%LOCALAPPDATA%\RepoMind\data\repomind.db`。备份前先退出控制窗口。
  升级或在 Windows“设置 → 应用”中卸载时也请先退出；卸载会保留数据目录。

## 从源码构建

以下命令只供打包者使用。在 Windows x64 上准备含 Tcl/Tk 的 Python 3.12 x64、
Node.js 22.13+ 和 [Inno Setup 7](https://jrsoftware.org/inno-setup/downloads)（本版使用 7.1.1）。
在仓库根目录执行；请使用专用构建虚拟环境，不要引入其他项目包。

```powershell
py -3.12 -m venv .local\win-builder
$python = ".\.local\win-builder\Scripts\python.exe"
& $python -m pip install -r api\requirements.lock pyinstaller==6.17.0 pyinstaller-hooks-contrib==2025.10
npm --prefix web ci --no-audit --no-fund
npm --prefix web run build
& $python -I packaging\windows\build.py --iscc "C:\Program Files\Inno Setup 7\ISCC.exe"
```

将 `--iscc` 替换为本机编译器路径；若 ISCC 在 PATH 中可省略。打包器校验依赖锁、读取
API 版本，用 PyInstaller 生成独立目录，再连同已构建的 `web/dist`、项目许可与依赖声明交由
Inno Setup 打包到 `release/`。图标 `mark.ico` 转自项目的 `web/public/mark.svg`。
不要在打包期间更新 API 或重建前端。此构建流程不做 Authenticode 代码签名。

## 安装包验收

仅在未安装 RepoMind 的测试账户运行。脚本会实际创建当前用户的卸载项和开始菜单快捷方式，
将程序和测试数据放在不同的临时目录中，验证 UI、演示任务、同源限制及服务退出，随后卸载，
检查数据保留，再清理测试目录。发现已有安装或同名开始菜单组时会停止。

```powershell
$setup = ".\release\RepoMind-Setup-1.1.67-x64.exe"
& $python -I packaging\windows\smoke.py $setup
# 可选：用本机 Chrome 检查模型设置的显示、启用、重新打开与清除。
npm --prefix qa ci --no-audit --no-fund
& $python -I packaging\windows\smoke.py $setup --browser
```

浏览器检查使用一次性占位值，不拉取模型列表、不发起外部推理；它不验证真实供应商连通性。
