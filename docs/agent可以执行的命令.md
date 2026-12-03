把 DSH 里由 `bash` 工具承载的命令映射到 Windows，需要先接受一个前提：**PowerShell 不是“Windows 版 bash”**。它的管道传递的是对象而非文本流，别名（如 `ls`、`cat`）虽然存在，但参数语义和错误行为与 bash 并不一致——`rm -rf` 在 PowerShell 里会直接失败。下面按类别给出可直接替换的命令，并在关键处标注 PowerShell 与 CMD 的差异。

---

### 📁 文件与目录操作

| Bash | PowerShell | CMD | 说明 |
|---|---|---|---|
| `ls -la` | `Get-ChildItem -Force` | `dir /a` | `-Force` 用于显示隐藏项 |
| `cd /path` | `Set-Location /path` | `cd /d /path` | CMD 跨盘符切换需要 `/d` |
| `pwd` | `Get-Location` | `cd`（不带参数） |  |
| `mkdir -p a/b` | `New-Item -ItemType Directory -Path a\b -Force` | `mkdir a\b` | PowerShell 的 `mkdir` 别名不带 `-p` 行为 |
| `cp -r src dst` | `Copy-Item src dst -Recurse` | `xcopy src dst /E /I` | CMD 的 `copy` **不支持目录**，要用 `xcopy` |
| `mv src dst` | `Move-Item src dst` | `move src dst` |  |
| `rm file` | `Remove-Item file` | `del file` |  |
| `rm -rf dir` | `Remove-Item dir -Recurse -Force` | `rmdir /s /q dir` | PowerShell 需要**显式加 `-Recurse -Force`** 才能达到 `-rf` 效果 |
| `touch file` | `New-Item file -ItemType File` | `type nul > file` |  |
| `cat file` | `Get-Content file` | `type file` |  |
| `head -n 20 file` | `Get-Content file -TotalCount 20` | — | CMD 无直接等价，需借 `more` 或 `findstr /n` 间接实现 |
| `tail -n 20 file` | `Get-Content file -Tail 20` | — |  |
| `find . -name "*.log"` | `Get-ChildItem -Recurse -Filter *.log` | `dir /s /b *.log` |  |

---

### 🔍 文本处理与搜索

**`grep` → `Select-String`**，这是 PowerShell 中最接近 grep 的原生命令，默认支持正则，`-SimpleMatch` 对应 `grep -F`，`-NotMatch` 对应 `grep -v`。

```powershell
# grep -rn "TODO" src/
Get-ChildItem src -Recurse | Select-String "TODO"

# grep -v "debug" app.log
Get-Content app.log | Select-String "debug" -NotMatch
```

在 CMD 中，对应的是 `findstr`：`findstr /s "TODO" *.txt` 可以递归搜索，但正则能力远弱于 grep。

**`sed` 在 Windows 上没有直接的原生等价物**。PowerShell 的惯用替代是 `-replace` 运算符配合 `Get-Content` / `Set-Content`：

```powershell
# sed -i 's/old/new/g' config.conf
(Get-Content config.conf) -replace 'old', 'new' | Set-Content config.conf
```
注意 `-replace` 走的是正则引擎，即使普通字符串替换也会编译正则；如果只是字面替换且文件很大，可以用 `.Replace()` 方法获得更好性能。`awk`、`sort`、`uniq`、`wc` 在 PowerShell 中分别对应 `ForEach-Object` / `Sort-Object` / `Get-Unique` / `Measure-Object`，但组合方式与 bash 管道差异较大，建议在 UI 侧**不要假设用户能直接迁移复杂的 bash 管道**，而是把常见的“搜索 + 过滤 + 统计”模式做成结构化操作。

---

### 📦 构建、测试与包管理

这类命令在 Windows 上**不一定需要转换**——`npm`、`cargo`、`pytest`、`python` 等本身就是跨平台的，PowerShell 和 CMD 直接执行即可。真正需要留意的是**链式命令的连接符**：

| Bash | PowerShell | CMD |
|---|---|---|
| `cmd1 && cmd2` | `cmd1; if ($?) { cmd2 }` | `cmd1 && cmd2` |
| `cmd1 \|\| cmd2` | `cmd1; if (-not $?) { cmd2 }` | `cmd1 \|\| cmd2` |

PowerShell 7+ 也支持 `&&` 和 `||`，但在旧版 Windows PowerShell 5.1 中不可用。如果 DSH 的 bash 工具描述里出现了 `git status --short && npm test` 这类命令，在 PowerShell 5.1 环境下需要按上表改写，或者直接让用户使用 `;` 分隔并自行处理退出码。

---

### 🔀 版本控制

`git` 本身是跨平台的，命令**不需要转换**。差异只在于**调用路径和 shell 环境**：在 PowerShell 中直接 `git status` 即可；在 CMD 中同样直接可用。唯一需要注意的是，如果原 bash 命令依赖了 Unix 工具链（如 `git diff | colordiff`），那需要把管道下游一并替换，而不是只换 `git` 本身。

---

### 🗜️ 归档与压缩

Windows 10（1803+）**自带 `tar` 和 `curl`**，它们就是原生可执行文件，不是 PowerShell 别名，因此在 PowerShell 和 CMD 中行为一致。

```powershell
# 解压 .tar.gz
tar -xf archive.tar.gz

# 创建 .tar.gz
tar -czf archive.tar.gz folder/
```

对于 `.zip`，PowerShell 的原生命令是 `Compress-Archive` / `Expand-Archive`，CMD 则可以用 `tar` 处理 zip（bsdtar 支持 zip），或使用 `compact` / `expand`（但 `expand` 主要用于 CAB，不推荐用于日常 zip）。

```powershell
# zip 压缩/解压
Compress-Archive -Path folder -DestinationPath archive.zip
Expand-Archive -Path archive.zip -DestinationPath folder
```

---

### 🌐 网络与外部调用

**关键陷阱：PowerShell 中裸 `curl` 是 `Invoke-WebRequest` 的别名，不识别 `-O` 等 curl 原生参数。** 要使用真正的 curl，必须写 **`curl.exe`**。

```powershell
# 下载并保留远程文件名
curl.exe -O https://example.com/file.zip

# 或者用 PowerShell 原生方式（需要手动指定输出文件名）
Invoke-WebRequest https://example.com/file.zip -OutFile file.zip
```

`wget` 在 Windows 上没有内置等价物，通常用 `curl.exe` 或 `Invoke-WebRequest` 替代。

---

### ⏳ 后台与长任务

这是 bash → Windows 转换中**语义差异最大**的一块。

**PowerShell** 中，`&` 后台运算符从 PowerShell 6.0 起可用，等价于把管道作为 job 在后台运行，返回 job 对象，用 `Get-Job` / `Receive-Job` 管理输出。

```powershell
# 后台运行，等效于 bash 的 &（但输出在 job 中，不会直接出现在终端）
npm run dev &
Get-Job
Receive-Job -Id <jobId>
```

`Start-Job` 是更显式的写法，但它在**独立会话**中运行，**不继承当前目录和环境变量**，适合真正的隔离任务，不适合“在当前工作目录后台起一个 dev server”这种场景。如果进程需要**在 PowerShell 退出后继续存活**，应使用 `Start-Process`，它与当前 shell 解耦，但**无法直接做输出重定向**。

**CMD** 中对应 `&` 的是 `start /b`，它在当前窗口后台运行，不弹新窗口。

```cmd
start /b python app.py > app.log 2>&1
```

映射到 DSH 的 `run_in_background` / `job_output` / `job_kill` 契约时，这意味着 Windows 下的“后台任务”需要区分**两种语义**：job（可被 `Receive-Job` 轮询输出、生命周期绑定 shell）与 process（独立存活、输出需重定向到文件）。你的 UI 在展示“后台任务”时，如果只提供一个通用的“运行中”状态，在 Windows 场景下会丢失这个关键区分。

---

### 🔐 环境变量与 Shell 状态

DSH 的 bash 工具有一个关键行为：**每次调用都是全新 shell，`cd` 和 `export` 不会跨调用保留**（除非使用持久化变体）。在 PowerShell 中，等价的状态设置方式是：

```powershell
# 设置环境变量（仅当前 PowerShell 会话有效）
$env:MY_VAR = "value"

# 读取
$env:MY_VAR
```

在 CMD 中是 `set MY_VAR=value` / `echo %MY_VAR%`。关键点在于：**PowerShell 的 `$env:` 变量同样只存在于当前进程/session 中**，如果 DSH 的 Windows 执行器每次命令都启动新的 PowerShell 进程，那么状态不保留这一契约与 bash 是**一致的**；如果使用持久化 PowerShell 会话，则状态会保留，需要在工具描述中明确告知模型“这个会话里 `$env:` 和 `Set-Location` 是跨调用有效的”。

---

### 💎 对你 UI 需求书的直接映射

把这些转换结果带回你正在整合的界面设计中，有三处**必须在功能设置里显式处理**，否则 Windows 用户会遇到“看起来能用、实际行为与预期不一致”的问题：

**第一，工具调用卡片上要展示“实际执行的命令形式”。** 如果 DSH 在 Windows 下把 `command` 交给 `powershell.exe` 执行，卡片上展示的就不应只是原始 bash 字符串，而应同时给出**转换后的 PowerShell/CMD 形式**，至少以可展开的方式呈现。用户需要知道 `rm -rf` 在这里变成了 `Remove-Item -Recurse -Force`，而不是以为它还在跑 bash。

**第二，`workdir` 的语义在 PowerShell 中需要重新校准。** 由于 `cd` 不跨调用保留，UI 上展示的“工作目录”应当是**每次命令实际被 spawn 时的当前目录**，而不是某个累积状态。如果使用持久化 PowerShell，则应在会话头部明确标注“此会话中的目录和环境变量会保留”，与无状态模式形成区分。

**第三，后台任务需要区分“job”与“detached process”。** `&` / `Start-Job` 产出的 job 绑定 PowerShell 会话，输出需要 `Receive-Job` 拉取；`Start-Process` / `start /b` 产出的进程独立存活，输出需要重定向。你的 `/jobs` 或后台任务面板如果只展示一个列表，至少在状态列上应能区分 `Job (session-bound)` 与 `Process (detached)`，否则用户在关闭会话后会困惑为什么任务“消失了”或“还在跑”。

