import { open } from '@tauri-apps/plugin-dialog'
import type {
  ActivateProfileResponse, AgentRunResult, Attachment, AvailableModelsResponse, BudgetResponse, ChatMsg,
  ConfigResponse, ConnectionStatus, DocInfo, EnvironmentInfo, FsEntry, LedgerSummary, MCPView, ModelConfig, ModelProfile,
  OcrStatus, PermissionRule, PersonaInfo, PlanView, PreferencesResponse, ProfilesResponse, SandboxStatus,
  SelfCheckResult, Session, SetConfigResponse, SkillInfo, Task, TaskMemory, UIPreferences, UsageInfo,
  ExpertInfo,
  RunEventRow, RunSummary,
  InteractionRequest, UserProfileResponse, WorkflowTemplate,
} from './types'

// API 基址：
// - Vite 开发服务器（5173）走 dev 代理，保持相对路径；
// - 打包进 Tauri 后页面源是 tauri://localhost / http://tauri.localhost，
//   相对路径会打到页面源而到不了引擎，必须直连本机引擎端口。
const BASE = (() => {
  if (typeof window === 'undefined') return ''
  const { protocol, port } = window.location
  if (protocol === 'http:' && port === '5173') return ''
  return 'http://127.0.0.1:8765'
})()

let cachedToken: string | null = null
async function engineToken(): Promise<string | null> {
  if (cachedToken) return cachedToken
  // 桌面窗口可能早于 sidecar 生成令牌文件；失败不缓存，下一次请求重试。
  const token = await tauriInvoke<string>('engine_token')
  if (token) cachedToken = token
  return token
}

async function requestInit(init?: RequestInit): Promise<RequestInit> {
  const token = await engineToken()
  const headers = new Headers(init?.headers)
  if (token) headers.set('X-Engine-Token', token)
  return { ...init, headers }
}

async function j<T>(path: string, init?: RequestInit): Promise<T> {
  let r: Response
  try {
    r = await fetch(BASE + path, await requestInit(init))
  } catch {
    // fetch 网络层失败（Failed to fetch / NetworkError）多半是引擎没在运行，
    // 抛人话错误，避免界面出现天书报错
    throw new Error('无法连接引擎（可能未启动或正在重启），请稍候重试或重启 SparrowWork')
  }
  if (!r.ok) throw new Error(`${path} ${r.status} ${await r.text()}`)
  return r.json()
}

/** 前端渲染异常上报（ErrorBoundary 用）：失败静默，不影响界面。 */
export function reportUiError(payload: { message: string; stack: string; component_stack: string; version: string }): void {
  void fetch(BASE + '/api/ui/error', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ...payload, url: window.location.href }),
  }).catch(() => { /* 上报失败忽略 */ })
}

/** 通用 SSE 读取（计划执行等非 chat 流复用 chat 的事件解析逻辑）。 */
async function sse(path: string, body: unknown,
                   onEvent: (event: string, data: Record<string, unknown>) => void,
                   signal?: AbortSignal): Promise<void> {
  const r = await fetch(BASE + path, await requestInit({
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body || {}), signal,
  }))
  if (!r.ok) throw new Error(`${path} ${r.status} ${await r.text()}`)
  const reader = r.body!.getReader()
  const decoder = new TextDecoder()
  let buf = ''
  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    buf += decoder.decode(value, { stream: true })
    const parts = buf.split('\n\n')
    buf = parts.pop() || ''
    for (const p of parts) {
      if (!p.startsWith('data: ')) continue
      const raw = p.slice(6).trim()
      if (raw === '[DONE]') continue
      try { const o = JSON.parse(raw); onEvent(o.event || 'message', o) } catch { /* ignore */ }
    }
  }
}

/** Tauri 桌面壳命令调用：仅在打包环境（__TAURI_INTERNALS__ 存在）生效，浏览器返回 null。 */
async function tauriInvoke<T>(cmd: string, args?: Record<string, unknown>): Promise<T | null> {
  const w = window as unknown as
    | { __TAURI_INTERNALS__?: { invoke: (c: string, a?: unknown) => Promise<T> } }
    | undefined
  if (!w?.__TAURI_INTERNALS__) return null
  try { return await w.__TAURI_INTERNALS__.invoke(cmd, args) } catch (e) {
    // open_path 失败要向用户展示原因（路径不存在等），其余命令保持静默
    if (cmd === 'open_path') throw e
    return null
  }
}

export interface EngineShellStatus {
  running: boolean
  endpoint: string
  engine_path: string
  last_error: string
}

/** 查询桌面壳引擎状态（engine_path / last_error 用于诊断）。 */
export const getEngineShellStatus = () => tauriInvoke<EngineShellStatus>('engine_status')

/** 桌面壳版本号（与安装包同源）；浏览器开发环境返回 null。 */
export const getAppVersion = () => tauriInvoke<string>('app_version')

/**
 * 用系统默认程序打开文件 / 资源管理器打开目录。
 * reveal=true 时在资源管理器中定位（选中）该路径。
 * 浏览器环境（无 Tauri 壳）返回 false，调用方可静默降级。
 */
export async function openPath(path: string, reveal = false): Promise<boolean> {
  try {
    const r = await tauriInvoke<null>('open_path', { path, reveal })
    return r !== null || true
  } catch {
    return false
  }
}
/** 触发桌面壳重启引擎；resolve 不代表已就绪，应轮询健康检查确认。 */
export const restartEngine = () => tauriInvoke<null>('restart_engine')

/** 打开系统文件夹选择器；浏览器开发环境返回 null，保留手动输入。 */
export async function chooseFolder(initial = ''): Promise<string | null> {
  const selected = await open({ directory: true, multiple: false, defaultPath: initial || undefined })
  return typeof selected === 'string' ? selected : null
}

/** 打开系统文件选择器（单选）；浏览器开发环境返回 null。 */
export async function chooseFile(filters?: { name: string; extensions: string[] }[]): Promise<string | null> {
  const selected = await open({ directory: false, multiple: false, filters })
  return typeof selected === 'string' ? selected : null
}

export const api = {
  /* ---- Plan 模式 ---- */
  createPlan: (goal: string, sessionId: string, taskId: string) =>
    j<{ ok: boolean; plan: PlanView }>('/api/plan/create', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ goal, session_id: sessionId, task_id: taskId }),
    }),
  plans: (taskId?: string) =>
    j<{ plans: PlanView[] }>(`/api/plans${taskId ? `?task_id=${encodeURIComponent(taskId)}` : ''}`),
  plan: (id: string) => j<{ ok: boolean; plan: PlanView }>(`/api/plan/${encodeURIComponent(id)}`),
  decidePlan: (id: string, decision: string, feedback = '') =>
    j<{ ok: boolean; plan: PlanView }>(`/api/plan/${encodeURIComponent(id)}/decide`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ decision, feedback }),
    }),
  regeneratePlan: (id: string, feedback: string) =>
    j<{ ok: boolean; plan: PlanView }>(`/api/plan/${encodeURIComponent(id)}/regenerate`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ feedback }),
    }),
  deletePlan: (id: string) =>
    j<{ ok: boolean }>(`/api/plan/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  executePlan: (id: string, onEvent: (e: string, d: Record<string, unknown>) => void, signal?: AbortSignal) =>
    sse(`/api/plan/${encodeURIComponent(id)}/execute`, {}, onEvent, signal),

  /* ---- 账本 / 自检 / 沙箱 / OCR / 权限规则 / 子代理 ---- */
  ledger: () => j<LedgerSummary>('/api/ledger'),
  selfcheck: () => j<SelfCheckResult>('/api/model/reasoning/selfcheck', { method: 'POST' }),
  sandbox: () => j<SandboxStatus>('/api/sandbox'),
  sandboxTest: () => j<{ ok: boolean; content: string; meta: Record<string, unknown> }>(
    '/api/sandbox/test', { method: 'POST' }),
  ocrStatus: () => j<OcrStatus>('/api/ocr/status'),
  permissionRules: () => j<{ rules: PermissionRule[] }>('/api/permission/rules'),
  setPermissionRules: (rules: PermissionRule[]) =>
    j<Record<string, unknown>>('/api/permission/rules', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ rules }),
    }),
  setSandbox: (sandbox: Record<string, unknown>) =>
    j<Record<string, unknown>>('/api/environment/permission', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ sandbox }),
    }),
  forkSession: (sid: string, title = '') =>
    j<{ ok: boolean; session_id: string }>(`/api/sessions/${encodeURIComponent(sid)}/fork`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title }),
    }),
  exportSession: (sid: string) =>
    j<Record<string, unknown>>(`/api/sessions/${encodeURIComponent(sid)}/export`),
  runAgents: (goal: string, roles: string[], max_concurrency = 3) =>
    j<AgentRunResult>('/api/agents/run', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ goal, roles, max_concurrency }),
    }),
  stepsState: (docId: string, question: string) =>
    j<{ state: unknown }>(`/api/steps/state?doc_id=${encodeURIComponent(docId)}&question=${encodeURIComponent(question)}`),

  profile: () => j<{ profile: ModelProfile | null; mode: string; usage_policy: string; connection?: ConnectionStatus }>('/api/model/profile'),
  setMode: (mode: string) => j('/api/model/mode', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ mode }),
  }),
  setReasoning: (mode: string) => j('/api/model/reasoning', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ mode }),
  }),
  tasks: () => j<Task[]>('/api/tasks'),
  createTask: (payload: { title?: string; goal?: string; profile_id?: string; workspace?: string; workspace_mode?: 'create' | 'existing' | 'inherit'; requirement?: string }) =>
    j<{ id: string; session_id: string; task: Task }>('/api/tasks', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
    }),
  updateTask: (id: string, patch: Partial<Pick<Task, 'title' | 'goal' | 'status' | 'profile_id' | 'workspace'>> & { requirement?: string; workspace_mode?: 'create' | 'existing' | 'inherit' }) =>
    j<Task>(`/api/tasks/${encodeURIComponent(id)}`, {
      method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(patch),
    }),
  deleteTask: (id: string) =>
    j<{ ok: boolean; tasks: Task[] }>(`/api/tasks/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  taskMemories: (taskId: string) =>
    j<TaskMemory[]>(`/api/tasks/${encodeURIComponent(taskId)}/memories`),
  addTaskMemory: (taskId: string, content: string) =>
    j<TaskMemory>(`/api/tasks/${encodeURIComponent(taskId)}/memories`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ content, source: 'manual' }),
    }),
  deleteTaskMemory: (taskId: string, memoryId: string) =>
    j(`/api/tasks/${encodeURIComponent(taskId)}/memories/${encodeURIComponent(memoryId)}`, { method: 'DELETE' }),
  generateTaskPlan: (taskId: string, requirement?: string) =>
    j<Task>(`/api/tasks/${encodeURIComponent(taskId)}/plan`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(requirement ? { requirement } : {}),
    }),
  createTaskSession: (taskId: string) =>
    j<{ id: string; task_id: string }>(`/api/tasks/${encodeURIComponent(taskId)}/sessions`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
    }),
  sessions: (taskId?: string) => j<Session[]>('/api/sessions' + (taskId ? `?task_id=${encodeURIComponent(taskId)}` : '')),
  createSession: (title = '', taskId?: string) => j<{ id: string }>('/api/sessions', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ title, task_id: taskId }),
  }),
  deleteSession: (id: string) => j(`/api/sessions/${id}`, { method: 'DELETE' }),
  messages: (sid: string) => j<Array<{ role: string; content: string; created_at?: string }>>(`/api/sessions/${sid}/messages`),
  documents: (taskId = '') =>
    j<Array<Record<string, unknown>>>('/api/documents' + (taskId ? `?task_id=${encodeURIComponent(taskId)}` : '')),
  budget: () => j<BudgetResponse>('/api/context/budget'),
  config: () => j<ConfigResponse>('/api/config'),
  setConfig: (model: Partial<ModelConfig>) => j<SetConfigResponse>('/api/config', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ model }),
  }),
  saveConfig: (patch: Record<string, unknown>) => j<Record<string, unknown>>('/api/config', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(patch),
  }),
  profiles: () => j<ProfilesResponse>('/api/model/profiles'),
  saveProfile: (id: string, name: string, model: Partial<ModelConfig>) =>
    j<ProfilesResponse>('/api/model/profiles', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id, name, model }),
    }),
  deleteProfile: (id: string) =>
    j<ProfilesResponse>(`/api/model/profiles/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  activateProfile: (id: string) =>
    j<ActivateProfileResponse>(`/api/model/profiles/${encodeURIComponent(id)}/activate`, {
      method: 'POST',
    }),
  environment: () => j<EnvironmentInfo>('/api/environment'),
  setWorkspace: (path: string, shell: string) => j<EnvironmentInfo>('/api/environment/workspace', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ path, shell }),
  }),
  setPermission: (patch: string | {
    preset?: string; confirm_high_risk?: boolean; confirm_medium_risk?: boolean; confirm_timeout?: number
  }) => j<EnvironmentInfo>('/api/environment/permission', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(typeof patch === 'string' ? { preset: patch } : patch),
  }),
  decidePermission: (requestId: string, decision: string) =>
    j<{ ok: boolean; request_id: string; signature: string; decision: string }>('/api/permission/decide', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ request_id: requestId, decision }),
    }),
  cancelPermissions: (ids: string[]) =>
    j<{ ok: boolean; cancelled: number }>('/api/permission/cancel', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ request_ids: ids }),
    }),
  // R17 交互卡
  pendingInteractions: () =>
    j<{ pending: Array<{ request_id: string; detail: InteractionRequest }> }>('/api/interaction/pending'),
  decideInteraction: (requestId: string, choice: string, freeText?: string | null, cancelled = false) =>
    j<{ ok: boolean; request_id: string; choice?: string; free_text?: string | null; cancelled?: boolean }>(
      '/api/interaction/decide', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ request_id: requestId, choice, free_text: freeText ?? null, cancelled }),
      },
    ),
  // R19 用户画像
  userProfile: () => j<UserProfileResponse>('/api/user-profile'),
  saveUserProfile: (patch: Record<string, unknown>) =>
    j<UserProfileResponse>('/api/user-profile', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(patch),
    }),
  resetUserProfile: () =>
    j<UserProfileResponse>('/api/user-profile', { method: 'DELETE' }),
  // R18 工作流模板
  workflows: () => j<{ workflows: WorkflowTemplate[] }>('/api/workflows'),
  toggleWorkflow: (id: string, enabled: boolean) =>
    j<{ workflows: WorkflowTemplate[] }>(`/api/workflows/${encodeURIComponent(id)}/enabled`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled }),
    }),
  importWorkflow: (text: string, nameHint = '') =>
    j<{ workflow: WorkflowTemplate; workflows: WorkflowTemplate[] }>('/api/workflows/import', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text, name_hint: nameHint }),
    }),
  runEvents: (runId: string, afterId = 0, limit = 200) =>
    j<{ ok: boolean; run_id: string; events: Array<Record<string, unknown>> }>(
      `/api/runs/${encodeURIComponent(runId)}/events?after_id=${afterId}&limit=${limit}`,
    ),
  sessionRuns: (sid: string, callId = '') =>
    j<{ ok: boolean; runs: RunSummary[] }>(
      `/api/sessions/${encodeURIComponent(sid)}/runs${callId ? `?call_id=${encodeURIComponent(callId)}` : ''}`,
    ),
  runEventsTyped: (runId: string, afterId = 0, limit = 500) =>
    j<{ ok: boolean; run_id: string; events: RunEventRow[] }>(
      `/api/runs/${encodeURIComponent(runId)}/events?after_id=${afterId}&limit=${limit}`,
    ),
  fsList: (path: string, taskId = '') =>
    j<{ ok: boolean; path: string; entries: FsEntry[] }>(
      `/api/fs/list?path=${encodeURIComponent(path)}&task_id=${encodeURIComponent(taskId)}`,
    ),
  fsRead: (path: string, maxChars = 200000) =>
    j<{ ok: boolean; path: string; kind: 'text' | 'image'; content?: string; data_url?: string; truncated?: boolean; size: number }>(
      `/api/fs/read?path=${encodeURIComponent(path)}&max_chars=${maxChars}`,
    ),
  compactSession: (sid: string) =>
    j<{ ok: boolean; compacted: boolean; kept: number; dropped?: number; note?: string }>(
      `/api/sessions/${encodeURIComponent(sid)}/compact`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' },
    ),
  runSpill: async (runId: string, spillId: string) => {
    const r = await fetch(BASE + `/api/runs/${encodeURIComponent(runId)}/spills/${encodeURIComponent(spillId)}`, await requestInit())
    if (!r.ok) throw new Error(`读取归档失败 ${r.status}`)
    return r.text()
  },
  cancelRun: (runId: string) =>
    j<{ ok: boolean; run: Record<string, unknown> }>(`/api/runs/${encodeURIComponent(runId)}/cancel`, {
      method: 'POST', body: '{}',
    }),
  clearAlwaysAllow: () => j<{ ok: boolean; always: string[] }>('/api/permission/always/clear', { method: 'POST' }),
  pendingPermissions: () =>
    j<{ pending: Array<{ request_id: string; detail: Record<string, unknown> }>; always: string[] }>(
      '/api/permission/pending'),
  skills: () => j<SkillInfo[]>('/api/skills'),
  skill: (id: string) => j<SkillInfo>(`/api/skills/${encodeURIComponent(id)}`),
  setSkillsEnabled: (ids: string[]) => j<{ enabled: string[] }>('/api/skills/enabled', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ enabled: ids }),
  }),
  createSkill: (body: { name: string; description: string; body: string; tags?: string[] }) =>
    j<SkillInfo>('/api/skills', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    }),
  updateSkill: (id: string, body: Partial<Pick<SkillInfo, 'name' | 'description' | 'body' | 'tags' | 'allowed_tools'>>) =>
    j<SkillInfo>(`/api/skills/${encodeURIComponent(id)}`, {
      method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    }),
  deleteSkill: (id: string) => j<{ ok: boolean }>(`/api/skills/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  invokeSkill: (id: string, taskId = '') =>
    j<{ ok: boolean; session_id: string; skill_id: string }>(`/api/skills/${encodeURIComponent(id)}/invoke`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ task_id: taskId }),
    }),
  importSkillZip: (file: File) => {
    const fd = new FormData()
    fd.append('file', file)
    return j<{ ok: boolean; count: number; imported: SkillInfo[] }>('/api/skills/import', {
      method: 'POST', body: fd,
    })
  },
  importSkillFolder: (path: string) =>
    j<{ ok: boolean; count: number; imported: SkillInfo[] }>('/api/skills/import-folder', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ path }),
    }),
  experts: () => j<ExpertInfo[]>('/api/experts'),
  createExpert: (body: { name: string; description: string; prompt: string; skills?: string[]; tags?: string[] }) =>
    j<ExpertInfo>('/api/experts', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    }),
  updateExpert: (id: string, body: Partial<Pick<ExpertInfo, 'name' | 'description' | 'prompt' | 'skills' | 'tags'>>) =>
    j<ExpertInfo>(`/api/experts/${encodeURIComponent(id)}`, {
      method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    }),
  deleteExpert: (id: string) => j<{ ok: boolean }>(`/api/experts/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  activateExpert: (id: string) =>
    j<{ active: string | null }>(`/api/experts/${encodeURIComponent(id)}/activate`, { method: 'POST' }),
  mcpServers: () => j<MCPView>('/api/mcp/servers'),
  saveMcpServer: (payload: {
    id: string; transport: string; enabled: boolean;
    command?: string; args?: string[]; url?: string; headers?: Record<string, string>; env?: Record<string, string>;
  }) => j<MCPView>('/api/mcp/servers', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
  }),
  deleteMcpServer: (id: string) => j<MCPView>(`/api/mcp/servers/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  reconnectMcp: () => j<MCPView>('/api/mcp/reconnect', { method: 'POST' }),
  preferences: () => j<PreferencesResponse>('/api/preferences'),
  setPreferences: (patch: { ui?: Partial<UIPreferences>; persona?: Partial<PersonaInfo> }) =>
    j<PreferencesResponse>('/api/preferences', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(patch),
    }),
  availableModels: (baseUrl?: string, apiKey?: string) => {
    const q = new URLSearchParams()
    if (baseUrl) q.set('base_url', baseUrl)
    if (apiKey) q.set('api_key', apiKey)
    const s = q.toString()
    return j<AvailableModelsResponse>('/api/models/available' + (s ? '?' + s : ''))
  },

  async upload(file: File, taskId = ''): Promise<DocInfo> {
    const fd = new FormData()
    fd.append('file', file)
    if (taskId) fd.append('task_id', taskId)
    return j<DocInfo>('/api/documents/upload', { method: 'POST', body: fd })
  },

  async deleteDocument(docId: string): Promise<void> {
    await j<{ ok: boolean }>(`/api/documents/${encodeURIComponent(docId)}`, { method: 'DELETE' })
  },

  async chat(
    sessionId: string,
    message: string,
    docIds: string[],
    onEvent: (event: string, data: Record<string, unknown>) => void,
    signal?: AbortSignal,
    taskId?: string,
    images?: string[],
    mentions?: string[],
    wakeSkills?: string[],
  ): Promise<void> {
    const r = await fetch(BASE + '/api/chat', await requestInit({
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: sessionId, message, doc_ids: docIds,
                             task_id: taskId, images: images || [], mentions: mentions || [],
                             wake_skills: wakeSkills || [] }),
      signal,
    }))
    if (!r.ok) throw new Error(await r.text())
    const reader = r.body!.getReader()
    const decoder = new TextDecoder()
    let buf = ''
    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      buf += decoder.decode(value, { stream: true })
      const parts = buf.split('\n\n')
      buf = parts.pop() || ''
      for (const p of parts) {
        if (!p.startsWith('data: ')) continue
        const raw = p.slice(6).trim()
        if (raw === '[DONE]') continue
        let obj: Record<string, unknown>
        try {
          obj = JSON.parse(raw)
        } catch { continue }
        // 逐事件隔离：单个事件处理异常不影响后续流式接收与界面渲染
        try {
          onEvent(String(obj.event || 'message'), obj)
        } catch (err) { console.error('[chat event]', obj.event, err) }
      }
    }
  },
}

export function newMsg(role: ChatMsg['role'], content: string, attachments?: Attachment[]): ChatMsg {
  return { id: Math.random().toString(36).slice(2), role, content, attachments }
}

export function toAttachment(d: DocInfo): Attachment {
  return { doc_id: d.doc_id, name: d.name || d.doc_id, type: d.type, blocks: d.blocks, tokens: d.total_tokens }
}
