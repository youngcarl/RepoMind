# 把外部 Git 修改转成可复核补丁

在 Cursor、Claude Code 或其他工具改过的工作树里，选取**与本地变更一致的基线**。RepoMind 不读取编辑器会话、调用模型或推测是谁写了补丁；它把外部差异按给定行号应用在内存里的源码快照上，再从实际改动重新生成规范差异。

## 本地预检

以下从 RepoMind 根目录运行。示例假设目标仓库最近一次提交是正确的基线，只导出已有文件的未提交修改。先准备空的输出目录和新的文件名，尤其是 Git 的 `--output` 会覆盖同名文件。不要把输出放进业务仓库。

```powershell
python -I -S scripts/snapshot.py "D:\src\shop" "D:\review\base.zip"
git -C "D:\src\shop" diff --no-ext-diff --no-textconv --full-index --output="D:\review\change.diff" HEAD --
python -I -S scripts/check_external_diff.py "D:\review\base.zip" "D:\review\change.diff"
```

预检器只用 Python 标准库。默认不写文件、不解压、不执行补丁内容，不输出源码和文件名。成功返回码 0；需要路径清单时加 `--show-paths`。字段说明：

- `base`、`candidate`：按 RepoMind 的快照格式计算的基线、候选结果摘要，不是 Git commit ID。
- `raw_sha256`、`patch_sha256`：输入原字节、规范补丁 UTF-8 字节的 SHA-256；上下文宽度、Git 头或传输换行变化都可能使两者不同。
- `changed`：涉及的已有文件数。`scope=text-replay` 仅代表规范补丁能精确重放，**不代表通过静态检查、测试或人工审批**。

若手中已有可信的 64 位小写基线摘要，可强制对齐并导出规范补丁供独立检查：

```powershell
python -I -S scripts/check_external_diff.py "D:\review\base.zip" "D:\review\change.diff" --expect-base "替换为基线摘要" --output "D:\review\review.patch"
```

导出要求目录已存在、文件名以 `.patch` 或 `.diff` 结尾且尚未使用。通过同目录临时文件和硬链接发布，避免覆盖原文件；不支持硬链接的文件系统直接失败。**导出的补丁包含源码，请按源码管理。** 预检失败返回码 1，仅报告阶段 `snapshot`（ZIP）、`base`（摘要）、`diff`（输入或基线不匹配）、`replay`（结果重放）、`output`（导出）。命令行参数错误返回码 2。

## 接受的格式与限制

- UTF-8 无 BOM，输入、规范补丁各限 64 KiB，最后须有换行。统一 CRLF 作为传输格式转为 LF；混合换行、源文件本身的 CRLF 差异、文件换行风格变更不支持。用 Git 的 `--output` 避免旧版 PowerShell 重定向转码。
- 支持标准 `--- a/…` 和 `+++ b/…` 统一差异，以及带 `diff --git` 头的 Git 文本差异。Git 文件名支持未转义 UTF-8、默认八进制引号、空格和明确的 `--no-prefix`。无 Git 头时不猜测路径前缀。若有 `index` 行，校验两端 Git blob ID（SHA-1 或 SHA-256，至少 4 个十六进制字符）；短前缀不能证明来源，建议 `--full-index`。
- 最多 4 个原有文件、1024 个区块。支持不同上下文宽度、函数标签（含开头分隔空格最多 2 KiB）和文件末尾无换行标记。严格核对行号、上下文、删除行和文件头，不会在其他位置搜索相似代码。零上下文且没有索引时无法据此判断基线是否正确，应另行核对基线摘要。
- 拒绝新建、删除、重命名、复制、模式修改、二进制、合并差异、邮件封装和路径重复。不会丢掉失败的文件后继续。Git 不会自动包含未跟踪文件；预检器只能核对提供的文本，无法发现导出前遗漏的变更。
- 与上传相同，ZIP 经源码类型、路径、大小与敏感内容过滤，并可能移除统一外层目录；只接受剩余快照中的路径。基线和结果都必须满足快照限制。文本校验不是行为验证，也不会还原外部工具收到的模型上下文。

## 复现

```powershell
python -m pytest -q api/tests/test_external_diff.py api/tests/test_external_diff_git.py api/tests/test_external_diff_cli.py
```

Git 对照测试仅在临时目录创建合成仓库，覆盖 SHA-1 / SHA-256、空文件、末尾无换行、带空格的中文路径、多种上下文宽度和差异算法。把规范补丁交给独立的 `git apply --cached`，再核对暂存区与期望文件无差异。缺少 Git 或不支持 SHA-256 时相应用例会跳过。
