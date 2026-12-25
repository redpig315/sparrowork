# SparrowWork — 本地小模型 Code Agent

<p align="center">
  <img src="docs/ui-preview.png" alt="SparrowWork 界面预览" width="780" />
</p>

**SparrowWork** 是一个面向本地 GGUF 小模型（llama.cpp / llama-server）的桌面 Code Agent，同时支持接入云端大模型补充。Tauri 2 + React 前端壳，Python FastAPI 引擎，SQLite 会话存储——专为**内网离线 / 本地优先**场景设计。

核心思路：小模型负责日常对话与代码任务（本地推理，数据不出网），需要更强能力时可一键切换云端模型；所有工具执行都有权限沙箱与命令确认机制。

## 功能特性

### Agent 核心
- **真流式输出**：SSE 逐 token 推送，含思维链（reasoning）、工具调用、执行轨迹全程可视化
- **多步工具调用**：read / write / edit / list / grep / glob / run_command / 原生文件操作等，步数不设上限
- **浏览器子代理（Playwright）**：给 agent 一套 `browser_*` 工具（打开页面 / 可交互元素快照 / 按 ref 点击填写 / 按键 / 截图 / JS 执行），可模拟登录内网系统、填表、抓取数据——小模型不读 HTML 源码，只读压缩成文本的页面快照；驱动系统自带 Edge / Chrome（**内网离线零下载**），导航与页面操作走权限审批，会话结束自动回收并保存登录态
- **权限三预设**：只读 / 工作区可写 / 完全访问，另有 per-tool 权限矩阵 + 危险命令弹窗确认（支持"始终允许同类"）
- **PowerShell 命令翻译**：小模型输出的 Unix 命令自动翻译为 Windows PowerShell 等价命令（sed 正则、&& 链等），原生 rm/cp/mv 走 shutil 通道绕过 shell 差异
- **上下文精算**：上下文预算自动拆解（模型画像 + 校准器），自动压缩历史（/compact），LLM 复核任务完成度并给出差距报告

### 知识与扩展
- **任务文档库**：文档按任务维度上传管理（PDF/Word/PPT/Excel），大纲索引 + 关键词检索工具
- **技能系统（SKILL.md）**：渐进加载（平时只注入简介，命中才注入全文）；支持 **ZIP / 文件夹导入**，技能可携带脚本，注入时自动列出可执行脚本清单；对话输入框支持 `/技能名` 或 `@技能` 唤醒
- **专家系统**：角色提示词 + 关联技能包，激活后接管对话，支持关键词唤醒
- **MCP 接入**：本地 stdio 进程与远程 HTTP（Streamable HTTP / SSE），工具自动并入 Agent 工具列表；支持直接粘贴标准 `mcpServers` JSON 一键导入（兼容 Claude 等主流格式，含环境变量），UI 表单亦支持逐项填写
- **pip 工具**：执行任务缺 Python 模块时先检查再自动安装
- **模型灵活接入**：llama.cpp / Ollama / OpenAI 兼容端点，多 Profile 热切换，429 自动退避重试
- **Plan 模式（任务规划）**：复杂任务先只读探索并生成分步计划 → 人工三态审批（批准 / 带反馈重新规划 / 拒绝）→ 批准后逐步执行；计划持久化到 SQLite，跨重启可断点续跑；步骤工具白名单 + 风险分级 + 版本快照，执行进度实时勾选联动；支持并发执行闸门（重复执行立即拒绝，building 状态仅同一令牌可重入续跑）
- **通用交互卡（ask_user）**：模型可主动向用户提问并等待答复——选项按钮 + 自由输入框，卡片可携带知识库命中原文等依据；不设超时、只有取消；页面刷新后挂起中的卡片自动重建
- **工作流模板（声明式编排）**：YAML 模板声明步骤骨架与工具白名单，走 Plan 三态审批执行；内置「资料填写」「代码修复」模板，支持导入自定义 YAML；对话含触发关键词自动套用，或 `/工作流 名称` 主动唤醒；模板存 `data/workflows/`，与技能同构可增删改
- **用户画像（本地沉淀）**：每轮对话后台自动提炼跨任务稳定信号（角色 / 长期偏好 / 语气风格），合并进本地 `profile.json`（同值计数增置信、冲突累计到阈值才替换）；手工编辑过的字段加锁永不覆盖；画像压缩注入 system 影响称呼与详略；纯本地不出机器，可一键重置

### 桌面体验
- Tauri 2 独立打包（PyInstaller onedir 引擎 + WebView 前端），无 CMD 弹窗（CREATE_NO_WINDOW）
- **样式设置中心**：三套主题（暖米白纸张感 / 浅色 / 深色）+ 四种强调色 + 三档内容密度，界面字号 / 侧栏与产物面板宽度可调，改动实时预览、保存进本地配置
- 右侧可拖拽面板：文件 / 预览 / 改动 diff / 终端四标签
- 斜杠命令面板、@ 上下文引用、任务规划进度联动、遥测条（轮次 / 上下文占用）
- 执行轨迹三层展开 + call_id 反查定位

<p align="center">
  <img src="docs/ui-style-settings.png" alt="样式设置中心" width="560" />
</p>

## 架构

```
┌─────────────────────────────┐
│  Tauri 2 桌面壳 (Rust)       │  src-tauri/
│    └─ WebView: React UI      │  ui/
├─────────────────────────────┤
│  FastAPI 引擎 (Python)       │  engine/
│    ├─ agent/  工具循环        │
│    ├─ browser/ 浏览器子代理   │
│    ├─ context/ 上下文精算     │
│    ├─ docs/  文档解析检索     │
│    ├─ models/ 模型适配器      │
│    ├─ skills.py / experts.py │
│    └─ mcp.py  MCP 客户端     │
├─────────────────────────────┤
│  SQLite (WAL) 会话/任务存储   │
│  llama.cpp server / 云端 API │
└─────────────────────────────┘
```

## 快速开始

### 环境要求
- Python 3.11+（引擎）
- Node.js 18+（前端构建）
- Rust + Tauri 2 CLI（仅桌面打包需要）

### 1. 开发模式跑通（无需任何模型）

```bash
# 引擎（Mock 模型，全链路可跑通）
pip install -r engine/requirements.txt
python -m engine.main --mock --port 8765

# 前端
cd ui
npm install
npm run dev
```

浏览器访问 `http://127.0.0.1:5173`。

### 2. 连接真实本地模型（llama.cpp）

```bash
llama-server -m qwen3.5-4b-Q4_K_M.gguf -c 32768 \
  --jinja --chat-template-kwargs '{"enable_thinking": false}' \
  --reasoning-budget 0 --host 127.0.0.1 --port 8080
```

然后不带 `--mock` 启动引擎，或在应用「Agent 设置 → 模型」里配置端点：
`http://127.0.0.1:8080/v1`。也支持 Ollama、任意 OpenAI 兼容端点与云端模型，多 Profile 热切换。

### 3. 桌面打包（Windows）

```powershell
scripts/build_desktop_gnu.ps1
```

产物输出到 `dist/`：NSIS 安装包 + MSI。脚本自动完成 PyInstaller 打包、Cargo 版本同步与校验。

## 项目结构

```
├── engine/               # Python 引擎（FastAPI + Agent 工具循环）
│   ├── agent/            #   工具循环 loop.py、工具集 tools.py
│   ├── browser/          #   浏览器子代理（Playwright 会话管理 + browser_* 工具，驱动系统 Edge/Chrome）
│   ├── context/          #   上下文预算精算与历史压缩
│   ├── docs/             #   文档解析（PDF/Word/PPT/Excel）与检索
│   ├── models/           #   模型适配器（llamacpp/ollama/openai_compatible）
│   ├── main.py           #   API 入口（SSE 流式 / 会话 / 技能 / 专家 / MCP / 工作流 / 画像 / 浏览器）
│   ├── skills.py         #   技能发现/CRUD/导入(zip/文件夹)/渐进加载
│   ├── workflows.py      #   R18 工作流模板（发现/导入/关键词命中/启停），内置模板在 workflows_builtin/
│   ├── user_persona.py   #   R19 用户画像（后台提炼/合并规则/手工锁定/注入 prompt）
│   ├── experts.py        #   专家角色系统
│   ├── permission.py     #   权限沙箱与命令确认（含 R17 ask_user 交互卡通道）
│   └── mcp.py            #   MCP stdio/HTTP 客户端
├── ui/                   # React + Vite 前端
├── src-tauri/            # Tauri 2 桌面壳（Rust）
├── scripts/              # 构建/校验/启动脚本
├── skills/               # 内置示例技能（SKILL.md 格式）
├── docs/                 # 设计文档与需求规划
└── engine_entry.py       # PyInstaller 入口
```

## 文档

- [桌面化说明](docs/桌面化说明.md) — Tauri 桌面壳架构与打包细节
- [需求规划](docs/需求规划.md) — 版本演进路线（P0–P3 / A–B 档）
- [升级设计：工作流插件与用户画像](docs/升级设计-工作流插件与用户画像.md) — R17 交互卡 / R18 工作流模板 / R19 用户画像设计定稿
- [升级设计：浏览器子代理](docs/升级设计-浏览器子代理.md) — R20 Playwright 浏览器能力设计（快照协议 / 凭据安全 / 离线打包）
- [Agent 可执行的命令](docs/agent可以执行的命令.md) — 工具命令参考

## 安全说明

- 所有模型请求与工具执行默认限定在工作区内，越界操作需显式开启「完全访问」
- 危险命令（删除 / 格式化 / 注册表等）默认弹窗确认，可按类放行
- 浏览器子代理使用独立临时 profile（不复用你真实浏览器的登录态与 Cookie），页面操作走权限审批，引擎退出自动关闭浏览器
- 本地模型模式下数据不出网；接入云端模型时请自行评估合规要求

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
