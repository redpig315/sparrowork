export interface ModelProfile {
  model_id: string
  context_window: number
  is_multimodal: boolean
  tool_call_support: string
  reasoning_family: string | null
  provider: string
  is_local: boolean
  context_mode?: string
}

export interface Session {
  id: string
  task_id?: string
  title: string
  updated_at: string
  mode: string
}

/** 任务规划（R3，需求驱动，LLM 生成，存 tasks.meta.plan）。 */
export interface TaskPlan {
  goal: string
  decisions?: string[]
  steps?: Array<{ title: string; detail?: string }>
  acceptance?: string[]
  risks?: string[]
}

/** 任务扩展信息（requirement 需求描述 / plan 规划 / plan_error 规划失败原因）。 */
export interface TaskMeta {
  requirement?: string
  plan?: TaskPlan
  plan_updated_at?: string
  plan_error?: string
}

/** 任务：会话的上层工作单元，承载目标 / 状态 / 绑定档案 / 工作路径 / 规划。 */
export interface Task {
  id: string
  title: string
  goal: string
  status: 'active' | 'paused' | 'done'
  profile_id: string
  workspace: string
  meta?: TaskMeta
  session_count: number
  last_session_at: string | null
  created_at: string
  updated_at: string
}

/** 任务级记忆（R2）：跨会话沉淀，auto=每轮自动提炼 / manual=手动添加。 */
export interface TaskMemory {
  id: string
  task_id: string
  content: string
  source: 'auto' | 'manual'
  created_at: string
}

export interface Attachment {
  doc_id: string
  name: string
  type: string
  blocks: number
  tokens: number
}

export interface DocInfo extends Attachment {
  total_tokens: number
  meta: Record<string, unknown>
  outline: string[]
  preflight: {
    total_tokens: number
    budget: number
    over_limit: boolean
    steps: number
    hint: string
  }
  chunk_plan?: Array<{ index: number; tokens: number; preview: string }>
}

export type MsgRole = 'user' | 'assistant' | 'system' | 'tool'

/** 工具执行卡片：既是「执行窗口」也是「危险命令确认卡」。 */
export interface ToolCall {
  call_id?: string
  name: string
  ok?: boolean
  status: 'confirm' | 'running' | 'done' | 'denied'
  args?: unknown
  command?: string
  title?: string
  detail?: string
  danger?: boolean
  risk?: string
  reason?: string
  request_id?: string
  cwd?: string
  shell?: string
  timeout?: number
  output?: string[]
  output_total?: number   // 累计输出行数（含被 400 行缓冲丢弃的部分）        // 逐行输出，实时反映执行过程
  meta?: Record<string, unknown>
  duration_ms?: number
  expanded?: boolean
  decided?: boolean        // 已提交决定，防止重复点击
  run_id?: string          // 所属 run（轨迹反查用，来自 start 事件）
}

/** 轨迹视图：会话内一次运行的摘要（/api/sessions/{sid}/runs） */
export interface RunSummary {
  run_id: string
  session_id: string
  task_id?: string
  started_at: string
  ended_at: string
  events: number
  has_call?: boolean
}

/** 轨迹视图：run 内一条事件记录 */
export interface RunEventRow {
  id: number
  run_id: string
  event: string
  payload: Record<string, unknown>
  created_at: string
}

/** 右侧栏文件浏览条目（/api/fs/list） */
export interface FsEntry {
  name: string
  path: string
  dir: boolean
  size: number
  mtime: string
}

/** 右侧栏 diff 数据（由最近一次 write/edit 工具卡推导） */
export interface ArtifactDiff {
  path: string
  kind: 'write' | 'edit'
  added: string[]
  removed: string[]
  at: number
}

/** 右侧栏终端回看条目（bash 工具卡输出汇总） */
export interface TerminalEntry {
  command: string
  lines: string[]
  ok: boolean
  at: number
}

export type PermissionDecision = 'allow' | 'deny' | 'always' | 'cancel'

/** 超限文档分步编排的进度卡片。 */
export interface DocStep {
  index: number
  total: number
  preview?: string
  tokens?: number
  summary?: string
  status: 'running' | 'done'
}

export interface ChatMsg {
  id: string
  role: MsgRole
  content: string
  thinking?: string
  tools?: ToolCall[]
  steps?: DocStep[]
  attachments?: Attachment[]
  streaming?: boolean
  error?: boolean
  stopped?: boolean       // 用户主动停止生成（中性状态，不按错误渲染）
  copied?: boolean
  run_id?: string          // 本轮 run（轨迹反查用）
  mentions?: string[]      // B3 @ 引用（工作区文件 / 任务记忆）
  review?: {               // F-44 任务完成复核结论
    met: boolean | null
    summary: string
    gaps: string[]
  }
}

export interface UsageInfo {
  used: number
  total: number
  ratio: number
  level: 'ok' | 'warn' | 'danger' | 'overflow'
  breakdown?: BudgetBreakdown
}

export interface BudgetItem {
  role: string
  tokens: number
  preview: string
  is_tool: boolean
}

export interface BudgetBreakdown {
  mode: 'small' | 'large'
  context_window: number
  output_reserve: number
  tool_schema_tokens: number
  safety_margin: number
  system_tokens: number
  available_input: number
  input_tokens: number
  by_role: Record<string, number>
  items: BudgetItem[]
  headroom: number
  ratio: number
  level: 'ok' | 'warn' | 'danger' | 'overflow'
  calibration_factor: number
  note: string
}

export interface CalibrationInfo {
  enabled: boolean
  factor: number
  samples: number
  hits: number
  calibrated: boolean
}

export interface ModelConfig {
  base_url: string
  api_key: string
  model_id: string
  context_window: number
  provider: string
  request_timeout: number
  reasoning: string
  context_mode: string
  small_model_budget: number
  large_model_threshold: number
}

/** 模型连接状态：由后端真实探测得到，失败时 error 为可直接展示的中文原因。 */
export interface ConnectionStatus {
  ok: boolean
  error: string | null
  base_url: string
  model_id: string
}

export interface ConfigResponse {
  model: ModelConfig
  mock: boolean
  active_base_url: string
  profile: ModelProfile | null
  active_profile?: string
  connection?: ConnectionStatus
  engine_version?: string
  engine_data_dir?: string
}

export interface ActivateProfileResponse {
  ok: boolean
  active: string
  connection?: ConnectionStatus
  note?: string
}

export interface SetConfigResponse {
  ok: boolean
  config: ConfigResponse
  mock: boolean
  note: string
  profile: ModelProfile | null
  connection?: ConnectionStatus
}

/* 模型配置档案：本地 / 联网大模型分别保存，一键切换 */
export interface ModelProfileEntry {
  name: string
  model: ModelConfig   // api_key 为脱敏视图
}
export interface ProfilesResponse {
  profiles: Record<string, ModelProfileEntry>
  active: string
  current_model: string
}

export interface AvailableModel {
  id: string
  context_window: number | null
  is_multimodal: boolean
  owned_by: string
}

export interface AvailableModelsResponse {
  base_url: string
  current_model: string
  models: AvailableModel[]
  reachable: boolean
  error: string | null
}

export interface PlanStep {
  id: number
  title: string
  action: string
  tools: string[]
  risk: string
  status: string
  summary?: string  // R10：每步执行后的摘要（断点恢复时用）
}

export interface PlanView {
  id: string; session_id: string; task_id: string; goal: string; content: string
  plan: { goal: string; steps: PlanStep[]; risks: string[]; files: string[]; explore?: string }
  status: string; decision: string; feedback: string
  created_at: string; updated_at: string
  human_readable?: string  // R10：后端拼好的完整计划文本，前端直接渲染审批卡
  workflow_id?: string     // R18：来源工作流模板（空串表示自由规划）
}

// R17 交互卡：模型主动提问，等用户答复
export interface InteractionRequest {
  request_id: string
  call_id?: string
  question: string
  options: string[]
  allow_input: boolean
  context?: string
}

// R19 用户画像
export interface UserProfileData {
  identity: Record<string, string>
  persona: Record<string, string>
  roles: Array<{ role: string; confidence?: number; evidence?: string[]; updated?: string }>
  preferences: Array<{ key: string; value: string; source?: string; count?: number }>
  forbidden: string[]
  auto_distill: boolean
  manual_fields: string[]
}

export interface UserProfileResponse {
  profile: UserProfileData
  prompt: string
}

// R18 工作流模板
export interface WorkflowTemplate {
  id: string
  name: string
  description: string
  trigger_keywords: string[]
  steps_hint: Array<{ title: string; action: string; tools: string[] }>
  tools_whitelist: string[]
  risk: string
  builtin: boolean
  enabled: boolean
}

/* ---------- 账本 / 自检 / 沙箱 / OCR / 子代理 ---------- */
export interface LedgerSummary {
  calls: number; prompt_tokens: number; completion_tokens: number; total_tokens: number
  by_model: { model_id: string; calls: number; tokens: number }[]
  by_session: { session_id: string; calls: number; tokens: number }[]
  recent: Record<string, unknown>[]
}
export interface SelfCheckResult {
  ok: boolean; effective: boolean; message: string
  off: Record<string, unknown>; on: Record<string, unknown>; family?: string
}
export interface SandboxStatus {
  supported: boolean; enabled: boolean; backend: string
  memory_mb: number; max_processes: number
  restricted_token: boolean; restricted_token_reason: string; note: string
}
export interface OcrStatus {
  available: boolean; engine: string | null; path: string | null; message: string
}
export interface PermissionRule { tool: string; decision: 'allow' | 'ask' | 'deny' }
export interface AgentRunResult {
  ok: boolean; goal: string; roles: string[]; concurrency: number; ok_count: number
  results: { role: string; name: string; ok: boolean; content?: string; error?: string; duration_ms: number }[]
  summary: string
}

export interface BudgetResponse {
  mode: 'small' | 'large'
  model: {
    context_window: number
    output_reserve: number
    safety_margin: number
  }
  calibration: CalibrationInfo
  breakdown: BudgetBreakdown
}

/* ---------- 设置中心 ---------- */
export interface UIPreferences {
  theme: 'light' | 'dark' | 'sepia'
  accent: 'blue' | 'purple' | 'green' | 'orange'
  font_scale: number
  density: 'compact' | 'comfortable' | 'spacious'
  sidebar_width: number
  panel_width: number
  send_with: 'enter' | 'ctrl_enter'
  show_budget: boolean
}

export interface PersonaInfo {
  name: string
  role: string
  domain: string
  tasks: string
  style: string
  notes: string
  avatar?: string  // 头像：emoji 字符串或 data:image/... base64（R4）
}

/* ---------- 扩展中心：环境 / 工作区 / 技能 / MCP ---------- */
export interface EnvironmentInfo {
  os: string
  os_label: string
  os_version: string
  machine: string
  python: string
  shell: string
  workspace: string
  workspace_configured: string
  shell_choices: string[]
  permission_preset: 'readonly' | 'workspace_write' | 'full_access'
  confirm_high_risk: boolean
  confirm_medium_risk: boolean
  confirm_timeout: number
  always_allow: string[]
}

export interface SkillInfo {
  id: string
  name: string
  description: string
  tags: string[]
  allowed_tools: string[]
  path: string
  source: 'project' | 'workspace' | 'user' | 'data'
  enabled: boolean
  body?: string
  dir?: string
}

export interface ExpertInfo {
  id: string
  name: string
  description: string
  prompt?: string
  skills: string[]
  tags: string[]
  builtin?: boolean
  active?: boolean
}

export interface MCPServerInfo {
  transport: 'stdio' | 'http'
  enabled: boolean
  command?: string
  args?: string[]
  url?: string
  connected: boolean
  tools: string[]
  error: string | null
}
export interface MCPView {
  servers: Record<string, MCPServerInfo>
  total_tools: number
}

export interface CountItem { name: string; count: number }

export interface PreferencesResponse {
  ui: UIPreferences
  persona: PersonaInfo
  stats: {
    sessions: number
    user_messages: number
    assistant_messages: number
    documents: number
    tool_calls: number
    avg_question_chars: number
    top_hours: number[]
    hour_label: string
    doc_types: CountItem[]
    modes: CountItem[]
    reasonings: CountItem[]
    tools: CountItem[]
    keywords: Array<{ word: string; count: number }>
  }
  tags: string[]
  summary: string
  suggestions: string[]
  updated_at: string
}
