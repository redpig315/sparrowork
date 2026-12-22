import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { ClipboardEvent, CSSProperties, DragEvent, KeyboardEvent, ReactNode } from 'react'
import { api, chooseFolder, getAppVersion, getEngineShellStatus, newMsg, openPath, restartEngine, toAttachment } from './api'
import { DEFAULT_UI } from './AppearanceSettings'
import Markdown from './Markdown'
import SettingsCenter, { readLastSettingsTab } from './SettingsCenter'
import AdvancedPanel from './AdvancedPanel'
import TraceView from './TraceView'
import SidePanel, { type PanelTab } from './SidePanel'
import PlanProgress from './PlanProgress'
import type { SettingsTab } from './SettingsCenter'
import type {
  ArtifactDiff, Attachment, BudgetResponse, ChatMsg, ConfigResponse, DocInfo, EnvironmentInfo, ModelProfile,
  PermissionDecision, PersonaInfo, PlanView, ProfilesResponse, RunEventRow, Session, SkillInfo, Task, TaskMemory, TerminalEntry, ToolCall, UIPreferences, UsageInfo,
  InteractionRequest,
} from './types'
import './styles.css'

const LOGO = '/logo-512.png'

/** 单行超长截断：一行 base64/大输出可达数 MB，直接进 state 会压垮 WebView（白屏根因）。 */
const clampLine = (s: string, max = 4000): string =>
  s.length > max ? s.slice(0, max) + `…（已截断，原始长度 ${s.length} 字符）` : s

/* ---------- 内联图标（无 emoji，保持专业风） ---------- */
function Icon({ name, size = 16 }: { name: string; size?: number }) {
  const p: Record<string, ReactNode> = {
    plus: <path d="M12 5v14M5 12h14" />,
    search: <><circle cx="11" cy="11" r="7" /><path d="M20 20l-4-4" /></>,
    chat: <path d="M20 11.5a7.5 7.5 0 0 1-7.5 7.5 8.8 8.8 0 0 1-3-.5L4 21l1.4-4.2A7.5 7.5 0 1 1 20 11.5z" />,
    trash: <><path d="M4 7h16M9 7V4h6v3M6 7l1 14h10l1-14" /></>,
    paperclip: <path d="M20 11.5l-8 8a5 5 0 0 1-7-7l9-9a3.5 3.5 0 0 1 5 5l-9 9a2 2 0 0 1-3-3l8-8" />,
    send: <><path d="M4 12l16-8-6 16-3-6z" /><path d="M11 14l9-10" /></>,
    stop: <rect x="6" y="6" width="12" height="12" rx="2" />,
    copy: <><rect x="8" y="8" width="12" height="12" rx="2" /><path d="M16 8V5a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h3" /></>,
    check: <path d="M5 12l4 4L19 6" />,
    file: <><path d="M6 3h8l5 5v13H6z" /><path d="M14 3v5h5" /></>,
    book: <><path d="M4 5a2 2 0 0 1 2-2h13v18H6a2 2 0 0 1-2-2z" /><path d="M8 3v18" /></>,
    cpu: <><rect x="7" y="7" width="10" height="10" rx="2" /><path d="M9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3" /></>,
    panel: <><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M15 4v16" /></>,
    dots: <><circle cx="5" cy="12" r="1.5" /><circle cx="12" cy="12" r="1.5" /><circle cx="19" cy="12" r="1.5" /></>,
    close: <path d="M6 6l12 12M18 6L6 18" />,
    bolt: <path d="M13 2L4 14h7l-1 8 9-12h-7z" />,
    chevron: <path d="M9 6l6 6-6 6" />,
    refresh: <><path d="M20 11a8 8 0 1 0-2 6" /><path d="M20 4v7h-7" /></>,
    settings: <><circle cx="12" cy="12" r="3" /><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.9l.1.1-2.8 2.8-.1-.1a1.7 1.7 0 0 0-1.9-.3 1.7 1.7 0 0 0-1 1.5V21h-4v-.1a1.7 1.7 0 0 0-1-1.5 1.7 1.7 0 0 0-1.9.3l-.1.1L4.2 17l.1-.1a1.7 1.7 0 0 0 .3-1.9 1.7 1.7 0 0 0-1.5-1H3v-4h.1a1.7 1.7 0 0 0 1.5-1 1.7 1.7 0 0 0-.3-1.9L4.2 7 7 4.2l.1.1a1.7 1.7 0 0 0 1.9.3A1.7 1.7 0 0 0 10 3.1V3h4v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.9-.3l.1-.1L19.8 7l-.1.1a1.7 1.7 0 0 0-.3 1.9 1.7 1.7 0 0 0 1.5 1H21v4h-.1a1.7 1.7 0 0 0-1.5 1z" /></>,
    // 工具图标（按工具名映射）
    terminal: <><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M7 9l3 3-3 3M13 15h4" /></>,
    searchdoc: <><path d="M6 3h8l5 5v13H6z" /><path d="M14 3v5h5" /><circle cx="11" cy="14" r="2.5" /><path d="M13 16l2.5 2.5" /></>,
    pencil: <><path d="M4 20h4l11-11a2.1 2.1 0 0 0-3-3L5 17z" /><path d="M14 6l3 3" /></>,
    code: <><path d="M8 7l-5 5 5 5M16 7l5 5-5 5M14 4l-4 16" /></>,
    folder: <><path d="M3 6h7l2 2h9v11H3z" /></>,
    wrench: <path d="M14 6a4 4 0 0 0-5 5L4 16a2 2 0 0 0 3 3l5-5a4 4 0 0 0 5-5l-3 3-3-3z" />,
    globe: <><circle cx="12" cy="12" r="9" /><path d="M3 12h18M12 3a15 15 0 0 1 0 18M12 3a15 15 0 0 0 0 18" /></>,
    cloud: <path d="M6 18a4 4 0 0 1 0-8 5.5 5.5 0 0 1 10.6-1.5A3.8 3.8 0 0 1 18 18z" />,
    key: <><circle cx="8" cy="15" r="4" /><path d="M11 12l8-8M16 5l3 3M14 9l2 2" /></>,
    puzzle: <><path d="M10 3h4v2a2 2 0 1 0 4 0h3v4h-2a2 2 0 1 0 0 4h2v7h-4v-2a2 2 0 1 0-4 0v2H6v-4h2a2 2 0 1 0 0-4H6V3h4z" /></>,
    // 角色
    user: <><circle cx="12" cy="8" r="3.5" /><path d="M5 20a7 7 0 0 1 14 0" /></>,
    layers: <><path d="M12 3l9 5-9 5-9-5z" /><path d="M3 13l9 5 9-5" /><path d="M3 17l9 5 9-5" /></>,
    sparkle: <><path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z" /><path d="M19 16l.7 2.3L22 19l-2.3.7L19 22l-.7-2.3L16 19l2.3-.7z" /></>,
    info: <><circle cx="12" cy="12" r="9" /><path d="M12 11v5M12 8h.01" /></>,
    shield: <path d="M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z" />,
  }
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {p[name] || p.chat}
    </svg>
  )
}

// 工具名 → 图标名
const TOOL_ICON: Record<string, string> = {
  doc_search: 'searchdoc', read: 'file', write: 'pencil', edit: 'pencil',
  grep: 'search', glob: 'folder', bash: 'terminal', list_dir: 'folder',
  system_info: 'cpu', default: 'wrench',
}

/** 命令执行窗口：折叠态只占一行（工具名 / 命令首行 / 状态 / 耗时），展开后可看命令、输出与退出码。 */
function ExecCard({ t, onDecide, onToggle, onTrace }: {
  t: ToolCall
  onDecide: (rid: string, d: PermissionDecision) => void
  onToggle: (cid: string) => void
  onTrace?: (cid: string) => void
}) {
  const [showAll, setShowAll] = useState(false)
  const stateLabel = {
    confirm: '等待确认', running: '执行中…',
    done: t.ok ? '成功' : '失败', denied: '未执行',
  }[t.status]
  const code = t.meta?.code
  const expanded = t.expanded !== false
  const all = t.output || []
  const LIMIT = 20
  const shown = showAll ? all : all.slice(-LIMIT)
  const folded = all.length - shown.length
  // 后端只保留最近 400 行：把被丢弃的行数写清楚，避免误判「输出只有这么点」
  const dropped = Math.max(0, (t.output_total || 0) - all.length)
  const firstCmd = (t.command || '').split('\n')[0]
  const lines = shown.length
    ? shown
    : [t.status === 'running' ? '（等待输出…）' : t.status === 'confirm' ? '（确认后执行）' : '（无输出）']
  return (
    <div className={`exec-card ${t.status} ${t.danger ? 'danger' : ''} ${expanded ? 'expanded' : ''}`}>
      <div className="exec-head" role="button" tabIndex={0} aria-expanded={expanded}
        onClick={() => onToggle(t.call_id || '')}
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onToggle(t.call_id || '') }
        }}>
        <span className="tool-ico"><Icon name={TOOL_ICON[t.name] || TOOL_ICON.default} size={13} /></span>
        <b>{t.title || t.name}</b>
        {firstCmd && !expanded && <span className="exec-cmdline" title={t.command}>{firstCmd}</span>}
        <span className="exec-badge">{stateLabel}</span>
        {!!t.duration_ms && t.status === 'done' && <span className="exec-time">{t.duration_ms} ms</span>}
        {/* A-07 轨迹反查：从任一工具卡跳到轨迹视图定位记录 */}
        {t.call_id && onTrace && t.status !== 'confirm' && (
          <button className="exec-trace" title="在轨迹视图中查看该工具的完整执行记录"
            onClick={(e) => { e.stopPropagation(); onTrace(t.call_id || '') }}>轨迹</button>
        )}
        <span className="exec-caret"><Icon name="chevron" size={12} /></span>
      </div>
      {expanded && (
        <div className="exec-body">
          <div className="exec-cmd"><span className="exec-prompt">&gt;</span><code>{t.command || '(无命令)'}</code></div>
          {(() => {
            // Windows 翻译提示：展示实际执行的 PowerShell 命令（F-45）
            const tr = String((t.meta as Record<string, unknown> | undefined)?.translated || '')
            return tr ? (
              <div className="exec-cmd exec-translated">
                <span className="exec-prompt ps">PS&gt;</span>
                <code>{tr}</code>
              </div>
            ) : null
          })()}
          {t.detail && <div className="exec-detail">{t.detail}</div>}
          {folded > 0 && <div className="exec-note">已折叠前 {folded} 行，默认只显示末尾 {LIMIT} 行</div>}
          {dropped > 0 && <div className="exec-note danger">已省略前 {dropped} 行（仅保留最近 {all.length} 行）</div>}
          <div className="exec-out">
            {lines.map((ln, i) => <div key={i} className="exec-line">{ln || '\u00a0'}</div>)}
          </div>
          <div className="exec-foot">
            {t.cwd && <span>目录 {t.cwd}</span>}
            {t.shell && <span>Shell {t.shell}</span>}
            {code !== undefined && <span>退出码 {String(code)}</span>}
            {!!(t.output_total || all.length) && <span>{t.output_total || all.length} 行输出</span>}
            {t.risk && <span>风险 {t.risk}</span>}
            {all.length > LIMIT && (
              <button className="exec-more" onClick={(e) => { e.stopPropagation(); setShowAll((v) => !v) }}>
                {showAll ? '收起输出' : `查看全部 ${all.length} 行`}
              </button>
            )}
          </div>
        </div>
      )}
      {t.status === 'confirm' && (
        <div className="exec-confirm">
          <div className="confirm-title">
            <Icon name="bolt" size={13} /> 高危操作需要你确认
            {t.danger && <span className="confirm-danger">此操作可能不可恢复</span>}
          </div>
          <div className="confirm-reason">{t.reason || '该操作需要你确认后才会执行。'}</div>
          <div className="confirm-hint">
            {t.timeout || 180} 秒内未确认将自动取消 · 目录 {t.cwd || '当前工作区'}
          </div>
          <div className="confirm-btns">
            <button className="cf allow" disabled={t.decided}
              onClick={() => onDecide(t.request_id || '', 'allow')}>允许执行</button>
            <button className="cf always" disabled={t.decided}
              onClick={() => onDecide(t.request_id || '', 'always')}>始终允许同类</button>
            <button className="cf deny" disabled={t.decided}
              onClick={() => onDecide(t.request_id || '', 'deny')}>拒绝</button>
          </div>
        </div>
      )}
    </div>
  )
}

/** 连续工具调用分组：默认展开成一串单行摘要（每张卡仍可单独展开），可一键整组收起。 */
function ToolGroup({ tools, onDecide, onToggle, onTrace }: {
  tools: ToolCall[]
  onDecide: (rid: string, d: PermissionDecision) => void
  onToggle: (cid: string) => void
  onTrace?: (cid: string) => void
}) {
  const [open, setOpen] = useState(true)
  const okCount = tools.filter((t) => t.status === 'done' && t.ok).length
  const failCount = tools.filter((t) => t.status === 'done' && !t.ok).length
  const denied = tools.filter((t) => t.status === 'denied').length
  const running = tools.filter((t) => t.status === 'running').length
  const pending = tools.filter((t) => t.status === 'confirm').length
  const totalMs = tools.reduce((s, t) => s + (t.duration_ms || 0), 0)
  // 有待确认的危险命令时必须露出按钮，不能只留一行摘要
  const showBody = open || pending > 0
  const stats = [
    okCount ? `成功 ${okCount}` : '',
    failCount ? `失败 ${failCount}` : '',
    denied ? `未执行 ${denied}` : '',
    totalMs ? `${totalMs} ms` : '',
  ].filter(Boolean).join(' · ')
  return (
    <div className="tool-group">
      <div className="tg-head" role="button" tabIndex={0} aria-expanded={showBody}
        onClick={() => { if (!pending) setOpen((v) => !v) }}
        onKeyDown={(e) => {
          if ((e.key === 'Enter' || e.key === ' ') && !pending) { e.preventDefault(); setOpen((v) => !v) }
        }}>
        <Icon name="wrench" size={13} />
        <b>工具调用 {tools.length} 个</b>
        {stats && <span className="tg-stat">{stats}</span>}
        {!!running && <span className="tg-badge run">执行中 {running}</span>}
        {!!pending && <span className="tg-badge warn">待确认 {pending}</span>}
        <span className={`exec-caret ${showBody ? 'open' : ''}`}><Icon name="chevron" size={12} /></span>
      </div>
      {showBody && (
        <div className="tg-body">
          {tools.map((t, i) => (
            <ExecCard key={t.call_id || i} t={t} onDecide={onDecide} onToggle={onToggle} onTrace={onTrace} />
          ))}
        </div>
      )}
    </div>
  )
}

/**
 * 历史回放：把一轮 run 的 tool_start / tool_output / tool_end 事件还原成工具卡。
 * 字段与实时 SSE 一致；permission_request 不在此还原——仍挂起的确认由
 * restorePendingPermissions 单独恢复，避免历史卡与实时卡重复。
 */
function toolsFromEvents(events: RunEventRow[]): ToolCall[] {
  const tools: ToolCall[] = []
  const find = (cid: string) => tools.find((t) => t.call_id === cid)
  for (const ev of events) {
    const d = (ev.payload || {}) as Record<string, unknown>
    const cid = String(d.call_id || '')
    if (ev.event === 'tool_start' && cid) {
      const patch: ToolCall = {
        call_id: cid, name: String(d.name || ''), status: 'running',
        command: String(d.command || ''), title: String(d.title || String(d.name || '')),
        detail: String(d.detail || ''), danger: Boolean(d.danger), risk: String(d.risk || ''),
        cwd: String(d.cwd || ''), shell: String(d.shell || ''), args: d.args,
        output: [], expanded: false,
      }
      const cur = find(cid)
      if (cur) Object.assign(cur, patch)
      else tools.push(patch)
    } else if (ev.event === 'tool_output' && cid) {
      const cur = find(cid)
      if (!cur) continue
      cur.output = [...(cur.output || []), clampLine(String(d.text ?? ''))].slice(-400)
      cur.output_total = (cur.output_total ?? (cur.output?.length || 0)) + 1
    } else if (ev.event === 'tool_end' && cid) {
      const lines = String(d.content || '').split('\n').filter((l, i, arr) => !(arr.length === 1 && !l))
      const patch: Partial<ToolCall> = {
        status: d.status === 'denied' ? 'denied' : 'done',
        ok: Boolean(d.ok), meta: (d.meta as Record<string, unknown>) || {},
        duration_ms: Number(d.duration_ms || 0),
        title: String(d.title || ''), command: String(d.command || ''),
      }
      const cur = find(cid)
      if (cur) {
        Object.assign(cur, patch)
        if (!cur.output?.length) cur.output = lines.slice(0, 80).map((l) => clampLine(l))
        cur.output_total = Math.max(cur.output_total || 0, lines.length)
      } else {
        tools.push({
          call_id: cid, name: String(d.name || ''), expanded: false, ...patch,
          output: lines.slice(0, 80).map((l) => clampLine(l)),
          output_total: lines.length,
        } as ToolCall)
      }
    }
  }
  return tools
}

// 上手示例：前两个要真读/跑代码，需要工作目录；后两个纯文本即可
const EXAMPLES = [
  {
    icon: 'folder', title: '看仓库结构', needTask: true,
    text: '先梳理当前工作区的目录结构：说明每个目录负责什么、入口文件在哪，再告诉我该从哪个文件开始读。',
  },
  {
    icon: 'terminal', title: '跑测试修失败用例', needTask: true,
    text: '在当前工作区跑一遍测试，列出失败用例，定位原因并给出最小修复，改完再跑一次确认。',
  },
  {
    icon: 'code', title: '解释这个报错', needTask: false,
    text: '解释下面这段报错：指出最可能的原因、涉及哪个模块，以及下一步排查顺序。\n\n```\n（把报错贴在这里）\n```',
  },
  {
    icon: 'file', title: '总结文档要点', needTask: false,
    text: '总结这个文档的核心内容与关键结论，输出要点清单和需要我确认的遗留问题。',
  },
]

function timeGroup(dateStr: string): string {
  if (!dateStr) return '更早'
  const d = new Date(dateStr.replace(' ', 'T'))
  const now = new Date()
  const start = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime()
  const t = d.getTime()
  if (t >= start) return '今天'
  if (t >= start - 7 * 86400000) return '近 7 天'
  return '更早'
}

export default function App() {
  const [tasks, setTasks] = useState<Task[]>([])
  const [taskId, setTaskId] = useState('task_default')
  const [sessions, setSessions] = useState<Session[]>([])
  const [sid, setSid] = useState('')
  const [messages, setMessages] = useState<ChatMsg[]>([])
  // 切换会话/任务时的加载态：先出骨架，避免闪一下空欢迎页
  const [loadingSession, setLoadingSession] = useState(false)
  const [input, setInput] = useState('')
  const [attachments, setAttachments] = useState<Attachment[]>([])
  const [profile, setProfile] = useState<ModelProfile | null>(null)
  const [mode, setMode] = useState('small')
  const [reasoning, setReasoning] = useState('off')
  const [usage, setUsage] = useState<UsageInfo>({ used: 0, total: 32768, ratio: 0, level: 'ok' })
  const [budget, setBudget] = useState<BudgetResponse | null>(null)
  const [config, setConfig] = useState<ConfigResponse | null>(null)
  const [engineDead, setEngineDead] = useState(false)
  const [profiles, setProfiles] = useState<ProfilesResponse | null>(null)
  const [switchingProfile, setSwitchingProfile] = useState(false)
  const [profileMenuOpen, setProfileMenuOpen] = useState(false)
  // 顶栏「更多」：运行模式 / 推理等低频参数收进菜单，顶栏只留主操作
  const [moreMenuOpen, setMoreMenuOpen] = useState(false)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [settingsTab, setSettingsTab] = useState<SettingsTab>('model')
  const [settingsShowModel, setSettingsShowModel] = useState(true)
  const [ui, setUi] = useState<UIPreferences>(DEFAULT_UI)
  const uiBaseline = useRef<UIPreferences>(DEFAULT_UI)
  const [toast, setToast] = useState('')
  // 输入区就地错误（上传/解析失败等），比顶栏状态文字更靠近操作点
  const [composerError, setComposerError] = useState('')
  const [busy, setBusy] = useState(false)
  const [status, setStatus] = useState('连接中…')
  const [search, setSearch] = useState('')
  const [taskModal, setTaskModal] = useState<null | {
    id?: string; title: string; goal: string; workspace: string
    workspace_mode: 'create' | 'existing' | 'inherit'; requirement: string
    error?: string
  }>(null)
  // R2/R3：任务详情面板（规划 + 记忆）
  const [taskDetail, setTaskDetail] = useState<null | Task>(null)
  // 应用内确认框（替代 window.confirm：可用键盘、可统一样式、不阻塞主线程）
  const [askConfirm, setAskConfirm] = useState<null | {
    title: string; desc?: string; okText?: string; danger?: boolean; resolve: (ok: boolean) => void
  }>(null)
  const [taskMemories, setTaskMemories] = useState<TaskMemory[]>([])
  const [detailBusy, setDetailBusy] = useState(false)
  const [memInput, setMemInput] = useState('')
  // A4：任务记忆过滤（按内容/来源搜索）
  const [memFilter, setMemFilter] = useState('')
  const [planGenerating, setPlanGenerating] = useState(false)
  // R4：个人画像（含头像），顶栏显示
  const [persona, setPersona] = useState<PersonaInfo | null>(null)
  // 本任务文档弹层（原设置中心「文档」页签合并到这里）：列出 / 加入附件 / 删除
  const [docPickerOpen, setDocPickerOpen] = useState(false)
  const [docPickerDocs, setDocPickerDocs] = useState<DocInfo[]>([])
  const [docPickerLoading, setDocPickerLoading] = useState(false)
  const [dropActive, setDropActive] = useState(false)
  const [uploading, setUploading] = useState(0)
  const [advancedOpen, setAdvancedOpen] = useState(false)
  const [images, setImages] = useState<string[]>([])
  const imageRef = useRef<HTMLInputElement>(null)
  // 壳版本号（About 展示 / 升级核对）；引擎版本随 /api/config 提供
  const [shellVersion, setShellVersion] = useState('')
  // A1：环境信息（权限预设 / 审批超时 / 始终允许清单），输入区权限档位数据源
  const [env, setEnv] = useState<EnvironmentInfo | null>(null)
  const [permMenuOpen, setPermMenuOpen] = useState(false)
  // A2：会话级最后已知结果（ok=上轮正常完成 / error=上轮出错）；运行中/待审批实时推导
  const [sessionStates, setSessionStates] = useState<Record<string, 'ok' | 'error'>>({})

  /* ---- B 档（v0.8 透明度）---- */
  // B1 轨迹视图：主区「对话 / 轨迹」双标签 + 工具卡反查高亮
  const [view, setView] = useState<'chat' | 'trace'>('chat')
  const [highlightCall, setHighlightCall] = useState<string | null>(null)
  // B2 右侧产物面板：文件/预览/改动/终端；agent 首次写文件自动展开
  const [panelOpen, setPanelOpen] = useState(false)
  const [panelTab, setPanelTab] = useState<PanelTab>('files')
  // 用户手动收起过产物面板后，agent 写文件不再自动弹出（避免挤窄正在阅读的对话）
  const panelDismissedRef = useRef(false)
  const [panelPreviewPath, setPanelPreviewPath] = useState<string | null>(null)
  const [diffs, setDiffs] = useState<ArtifactDiff[]>([])
  const [terminal, setTerminal] = useState<TerminalEntry[]>([])
  // B3 斜杠命令 + @ 引用
  const [mentions, setMentions] = useState<string[]>([])
  const [wakeSkills, setWakeSkills] = useState<string[]>([])
  const [skillOptions, setSkillOptions] = useState<SkillInfo[]>([])
  const [cmdMenu, setCmdMenu] = useState<null | { kind: 'slash' | 'at'; query: string; index: number }>(null)
  const [atItems, setAtItems] = useState<Array<{ label: string; sub: string; value: string }>>([])
  // B4 规划步骤进度联动
  const [planProgress, setPlanProgress] = useState<Record<number, 'running' | 'done' | 'skipped'>>({})
  // R10 计划审批卡：后端在首轮对话生成 plan_generated 事件后弹出来，等用户三态审批
  const [planApproval, setPlanApproval] = useState<PlanView | null>(null)
  const [planDecisionBusy, setPlanDecisionBusy] = useState(false)
  // R17 交互卡：模型 ask_user 时挂起等待用户答复（不设超时）
  const [interactions, setInteractions] = useState<InteractionRequest[]>([])
  const [interactionBusy, setInteractionBusy] = useState('')
  const [interactionInput, setInteractionInput] = useState<Record<string, string>>({})
  // 审批卡内的「修改意见」输入（替代 window.prompt）
  const [planFeedbackOpen, setPlanFeedbackOpen] = useState(false)
  const [planFeedback, setPlanFeedback] = useState('')
  // B5 遥测条展开
  const [teleOpen, setTeleOpen] = useState(false)

  const abortRef = useRef<AbortController | null>(null)
  const runIdRef = useRef<string | null>(null)
  // B2：本次会话内工具调用参数快照（tool_start 捕获，tool_end 时推导 diff/终端回看）
  const callArgsRef = useRef<Record<string, Record<string, unknown>>>({})
  // 当前挂起的危险命令确认请求：中止生成时要一并取消，避免 SSE 流空等到超时
  const pendingRef = useRef<string[]>([])
  const chatScrollRef = useRef<HTMLDivElement>(null)
  // 只有用户仍停留在底部时才跟随流式输出滚动；上翻阅读历史时不再被拽回
  const pinnedRef = useRef(true)
  const fileRef = useRef<HTMLInputElement>(null)
  const taRef = useRef<HTMLTextAreaElement>(null)
  // 会话消息分桶：运行中允许切换会话，后台会话的流式更新写进自己的桶，既不丢也不串到当前界面
  const bucketsRef = useRef<Record<string, ChatMsg[]>>({})
  const sidRef = useRef('')
  // 危险命令请求 → 所属会话（切走会话后决定仍要落到正确的桶里）
  const ridSidRef = useRef<Record<string, string>>({})
  const [runningSid, setRunningSid] = useState('')
  const [waitingSid, setWaitingSid] = useState('')

  /** 切换当前会话：同步 ref，流式回调据此判断是否需要刷新界面 */
  const applySid = (id: string) => { sidRef.current = id; setSid(id) }
  /** 所有会话消息写入都走这里：先写对应会话桶，命中当前会话时再刷新界面 */
  const writeSessionMessages = (id: string, updater: (prev: ChatMsg[]) => ChatMsg[]) => {
    const next = updater(bucketsRef.current[id] || [])
    bucketsRef.current[id] = next
    if (!id || sidRef.current === id) setMessages(next)
  }

  // 启动时取桌面壳版本号（打包环境才有；开发浏览器环境静默为空）
  useEffect(() => { void getAppVersion().then((v) => { if (v) setShellVersion(v) }) }, [])

  const refresh = useCallback(async () => {
    try {
      const [t, s, p, b, c, pref, prof, e] = await Promise.all([
        api.tasks(), api.sessions(), api.profile(), api.budget(), api.config(), api.preferences(),
        api.profiles().catch(() => null),
        api.environment().catch(() => null),
      ])
      setTasks(t)
      setTaskId((cur) => (t.some((x) => x.id === cur) ? cur : (t[0]?.id || cur)))
      setSessions(s)
      setBudget(b)
      setConfig(c)
      setProfiles(prof)
      setUi(pref.ui)
      setPersona(pref.persona)
      setEnv(e)
      setProfile(p.profile)
      setMode(p.mode)
      const conn = c.connection || p.connection
      setStatus(conn && !conn.ok ? `模型连接异常：${conn.error || '未知错误'}` : '已连接')
      setEngineDead(false)
    } catch (e) {
      setStatus(`连接失败：${(e as Error).message}`)
      setEngineDead(true)
    }
  }, [])

  useEffect(() => { refresh() }, [refresh])
  // 引擎未连接时自动重试（每 4 秒），连上后横幅自动消失
  useEffect(() => {
    if (!engineDead) return
    const t = setInterval(() => { void refresh() }, 4000)
    return () => clearInterval(t)
  }, [engineDead, refresh])

  // 页面刷新后恢复仍挂起的危险命令确认卡（引擎保存了 permission_request 完整 payload）
  const restorePendingPermissions = useCallback(async () => {
    try {
      const { pending } = await api.pendingPermissions()
      if (!pending?.length) return
      const curSid = sidRef.current
      writeSessionMessages(curSid, (prev) => {
        const seen = new Set(prev.flatMap((m) => (m.tools || []).map((t) => t.request_id || '')))
        const cards: ToolCall[] = []
        for (const p of pending) {
          const rid = String(p.request_id || '')
          if (!rid || seen.has(rid)) continue
          if (!pendingRef.current.includes(rid)) pendingRef.current.push(rid)
          ridSidRef.current[rid] = curSid
          const d = (p.detail || {}) as Record<string, unknown>
          cards.push({
            call_id: String(d.call_id || rid), name: String(d.name || 'bash'),
            status: 'confirm' as const, command: String(d.command || ''),
            title: String(d.title || '执行确认'), detail: String(d.detail || ''),
            danger: Boolean(d.danger), risk: String(d.risk || ''),
            reason: String(d.reason || ''), request_id: rid,
            cwd: String(d.cwd || ''), shell: String(d.shell || ''),
            timeout: Number(d.timeout || 180), args: d.args,
            output: [], expanded: true,
          })
        }
        if (!cards.length) return prev
        return [...prev, {
          id: `sys_perm_${Date.now()}`, role: 'assistant' as const, content: '',
          tools: cards,
        }]
      })
      setStatus('检测到未确认的高危命令，请先做出决定')
    } catch { /* 引擎未连接时静默跳过 */ }
  }, [])

  useEffect(() => {
    if (!engineDead) void restorePendingPermissions()
  }, [engineDead, restorePendingPermissions])

  // R17：页面刷新后重建挂起中的交互卡（ask_user 不设超时，引擎侧仍挂着等答复）
  const restorePendingInteractions = useCallback(async () => {
    try {
      const { pending } = await api.pendingInteractions()
      if (!pending?.length) return
      setInteractions((prev) => {
        const known = new Set(prev.map((x) => x.request_id))
        const add = pending
          .map((p) => (p.detail || {}) as InteractionRequest)
          .filter((d) => d.request_id && !known.has(d.request_id))
        return add.length ? [...prev, ...add] : prev
      })
    } catch { /* 引擎未连接时静默跳过 */ }
  }, [])

  useEffect(() => {
    if (!engineDead) void restorePendingInteractions()
  }, [engineDead, restorePendingInteractions])

  // 重启桌面壳引擎：打包环境走 Tauri 命令；开发环境给出手动启动指引
  const restartShellEngine = async () => {
    const st = await getEngineShellStatus()
    if (st === null) {
      setStatus('开发环境请手动启动引擎：python -m uvicorn engine.main:app --port 8765')
      return
    }
    setStatus(st.last_error ? `重启引擎中（上次错误：${st.last_error}）…` : '正在重启引擎…')
    await restartEngine()
    setTimeout(() => void refresh(), 3000)
  }
  // 切换会话 / 切回对话视图时默认回到底部；其余情况只在贴底时跟随（避免把上翻阅读的用户拽回底部）
  useEffect(() => { pinnedRef.current = true }, [sid, view])
  useEffect(() => {
    if (!pinnedRef.current) return
    const el = chatScrollRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [messages])
  const onChatScroll = () => {
    const el = chatScrollRef.current
    if (!el) return
    pinnedRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 48
  }
  useEffect(() => {
    const el = taRef.current
    if (el) { el.style.height = 'auto'; el.style.height = Math.min(160, el.scrollHeight) + 'px' }
  }, [input])

  /** 应用内确认框：await 结果，替代 window.confirm（可键盘操作、样式统一） */
  const confirmDialog = (opts: { title: string; desc?: string; okText?: string; danger?: boolean }) =>
    new Promise<boolean>((resolve) => setAskConfirm({ ...opts, resolve }))
  const settleConfirm = (ok: boolean) => {
    askConfirm?.resolve(ok)
    setAskConfirm(null)
  }

  // 弹层统一 Esc 关闭：从最上层开始逐层关（设置中心自己处理 Esc，不重复介入）
  useEffect(() => {
    const onKey = (e: globalThis.KeyboardEvent) => {
      if (e.key !== 'Escape') return
      if (askConfirm) { askConfirm.resolve(false); setAskConfirm(null); return }
      if (permMenuOpen) { setPermMenuOpen(false); return }
      if (profileMenuOpen) { setProfileMenuOpen(false); return }
      if (moreMenuOpen) { setMoreMenuOpen(false); return }
      if (docPickerOpen) { setDocPickerOpen(false); return }
      if (cmdMenu) { setCmdMenu(null); return }
      if (taskModal) { setTaskModal(null); return }
      if (taskDetail) { setTaskDetail(null); return }
      if (advancedOpen) { setAdvancedOpen(false); return }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [askConfirm, permMenuOpen, profileMenuOpen, moreMenuOpen, docPickerOpen, cmdMenu, taskModal, taskDetail, advancedOpen])

  // 切换会话/任务时清空 B 档会话级状态（diff / 终端 / 规划进度 / 引用）
  const resetSessionExtras = () => {
    setDiffs([])
    setTerminal([])
    setPlanProgress({})
    setMentions([])
    setWakeSkills([])
    setCmdMenu(null)
  }

  /**
   * 历史回放：按轮读取 run_events，把 tool_start / tool_output / tool_end 还原成执行卡，
   * 按 created_at 与 run 起止时间对齐到对应助手消息上（只回放最近 8 轮，避免拉取过多事件）。
   */
  const replayTools = async (id: string, msgs: ChatMsg[], times: Record<string, string>) => {
    try {
      const { runs } = await api.sessionRuns(id)
      const recent = (runs || []).slice(-8)
      if (!recent.length) return
      const used = new Set<string>()
      const patches: Array<{ msgId: string; runId: string; tools: ToolCall[]; review?: ChatMsg['review'] }> = []
      const assistants = msgs.filter((m) => m.role === 'assistant')
      const revAssistants = [...assistants].reverse()
      // 从最近一轮往前配对：助手消息在本轮结束后才落库，因此取 created_at >= run.started_at 的最新一条
      for (const r of [...recent].reverse()) {
        const target = revAssistants.find((m) => !used.has(m.id)
          && (!r.started_at || !times[m.id] || times[m.id] >= r.started_at))
        if (!target) continue
        used.add(target.id)
        const { events } = await api.runEventsTyped(r.run_id, 0, 1000)
        const tools = toolsFromEvents(events || [])
        // F-44 后台复核：复核结论落 run_events（event=review），回放时还原复核卡
        const revEv = (events || []).find((e) => e.event === 'review')
        const review = revEv ? {
          met: typeof revEv.payload?.met === 'boolean' ? revEv.payload.met as boolean : null,
          summary: String(revEv.payload?.summary || ''),
          gaps: Array.isArray(revEv.payload?.gaps) ? (revEv.payload.gaps as unknown[]).map(String) : [],
        } as ChatMsg['review'] : undefined
        if (tools.length || review) patches.push({ msgId: target.id, runId: r.run_id, tools, review })
      }
      if (!patches.length) return
      // 以当前桶为基准合并：期间若已追加新消息或实时工具卡，都不会被历史数据覆盖
      writeSessionMessages(id, (prev) => prev.map((m) => {
        const hit = patches.find((p) => p.msgId === m.id)
        if (!hit || m.tools?.length) return m
        return { ...m, tools: hit.tools, run_id: hit.runId, review: m.review || hit.review }
      }))
    } catch { /* 轨迹不可用时静默降级为纯文本历史 */ }
  }

  /** 读取会话消息：写入会话桶并异步回放工具卡（旧会话也能看到当时的工具执行过程） */
  const loadSessionMessages = async (id: string) => {
    const raw = await api.messages(id)
    const msgs = raw.map((m) => newMsg(m.role as ChatMsg['role'], m.content))
    const times: Record<string, string> = {}
    msgs.forEach((m, i) => { const ts = raw[i]?.created_at; if (ts) times[m.id] = ts })
    writeSessionMessages(id, () => msgs)
    void replayTools(id, msgs, times)
  }

  const openSession = async (id: string) => {
    // 运行中不再禁止切换：切回去时优先用内存桶（含正在流式更新的内容）
    applySid(id)
    resetSessionExtras()
    const cached = bucketsRef.current[id]
    if (cached) { setMessages(cached); return }
    setLoadingSession(true)
    try { await loadSessionMessages(id) } finally { setLoadingSession(false) }
  }

  const newSession = async () => {
    if (busy) return
    const { id } = await api.createSession()
    await refresh()
    applySid(id)
    writeSessionMessages(id, () => [])
    setAttachments([])
    setInput('')
    resetSessionExtras()
    taRef.current?.focus()
  }

  const removeSession = async (id: string) => {
    const title = sessions.find((s) => s.id === id)?.title || '未命名会话'
    const ok = await confirmDialog({
      title: `删除会话「${title}」？`,
      desc: '会话内的消息会一并删除，且不可恢复；当前任务下其它会话不受影响。',
      okText: '删除会话', danger: true,
    })
    if (!ok) return
    await api.deleteSession(id)
    delete bucketsRef.current[id]
    if (id === sid) { applySid(''); writeSessionMessages('', () => []) }
    await refresh()
  }

  // ---------- 任务操作 ----------
  const openTask = async (id: string) => {
    if (id === taskId) return
    setTaskId(id)
    applySid('')
    writeSessionMessages('', () => [])
    setAttachments([])
    resetSessionExtras()
    setLoadingSession(true)
    try {
      const taskSessions = await api.sessions(id)
      if (taskSessions.length) {
        const first = taskSessions[0]
        applySid(first.id)
        const cached = bucketsRef.current[first.id]
        if (cached) setMessages(cached)
        else await loadSessionMessages(first.id)
      }
    } finally { setLoadingSession(false) }
  }

  const newTaskSession = async () => {
    if (busy) return
    const { id } = await api.createTaskSession(taskId)
    await refresh()
    applySid(id)
    writeSessionMessages(id, () => [])
    setAttachments([])
    setInput('')
    resetSessionExtras()
    taRef.current?.focus()
  }

  const saveTask = async () => {
    if (!taskModal) return
    const title = taskModal.title.trim() || '未命名任务'
    const ws = taskModal.workspace.trim()
    if (taskModal.workspace_mode === 'existing' && !ws) {
      setStatus('请浏览选择或输入一个已有文件夹')
      setTaskModal({ ...taskModal, error: '请浏览选择或输入一个已有文件夹' })
      return
    }
    setTaskModal({ ...taskModal, error: undefined })
    try {
      if (taskModal.id) {
        await api.updateTask(taskModal.id, {
          title, goal: taskModal.goal.trim(),
          workspace: ws, workspace_mode: taskModal.workspace_mode,
          requirement: taskModal.requirement.trim(),
        })
        setToast('任务已更新')
      } else {
        const r = await api.createTask({
          title, goal: taskModal.goal.trim(), profile_id: profiles?.active || 'local',
          workspace: ws, workspace_mode: taskModal.workspace_mode,
          requirement: taskModal.requirement.trim(),
        })
        setTaskId(r.id)
        applySid(r.session_id)
        writeSessionMessages(r.session_id, () => [])
        setAttachments([])
        setToast(taskModal.requirement.trim()
          ? `已创建任务「${title}」，正在生成规划…`
          : `已创建任务「${title}」`)
      }
      setTaskModal(null)
      setTimeout(() => setToast(''), 3000)
      await refresh()
    } catch (e) {
      setStatus(`任务保存失败：${(e as Error).message}`)
      // 弹窗就地提示：不用关掉弹窗再去顶栏找原因
      setTaskModal((cur) => (cur ? { ...cur, error: `保存失败：${(e as Error).message}` } : cur))
    }
  }

  // R2/R3：打开任务详情（规划 + 记忆）
  const openTaskDetail = async (t: Task) => {
    setTaskDetail(t)
    setMemInput('')
    try {
      setTaskMemories(await api.taskMemories(t.id))
    } catch {
      setTaskMemories([])
    }
  }

  const addMemory = async () => {
    if (!taskDetail || !memInput.trim()) return
    try {
      await api.addTaskMemory(taskDetail.id, memInput.trim())
      setMemInput('')
      setTaskMemories(await api.taskMemories(taskDetail.id))
      setToast('记忆已添加')
      setTimeout(() => setToast(''), 2000)
    } catch (e) {
      setStatus(`添加记忆失败：${(e as Error).message}`)
    }
  }

  const removeMemory = async (mid: string) => {
    if (!taskDetail) return
    await api.deleteTaskMemory(taskDetail.id, mid)
    setTaskMemories(await api.taskMemories(taskDetail.id))
  }

  const regeneratePlan = async () => {
    if (!taskDetail) return
    setPlanGenerating(true)
    try {
      const updated = await api.generateTaskPlan(taskDetail.id, taskDetail.meta?.requirement)
      setTaskDetail(updated)
      setToast('规划已生成')
      setTimeout(() => setToast(''), 2000)
      await refresh()
    } catch (e) {
      setStatus(`生成规划失败：${(e as Error).message}`)
    } finally {
      setPlanGenerating(false)
    }
  }

  // R17 交互卡答复：choice 选项 / freeText 自由输入 / cancelled 取消
  const answerInteraction = async (req: InteractionRequest, choice: string,
                                   freeText: string | null = null, cancelled = false) => {
    setInteractionBusy(req.request_id)
    try {
      await api.decideInteraction(req.request_id, choice, freeText, cancelled)
      setInteractions((prev) => prev.filter((x) => x.request_id !== req.request_id))
      setInteractionInput((prev) => { const n = { ...prev }; delete n[req.request_id]; return n })
      setStatus(cancelled ? '已取消本次提问' : '已提交选择，助手继续执行…')
    } catch (e) {
      setStatus(`提交失败：${(e as Error).message}`)
    } finally {
      setInteractionBusy('')
    }
  }

  // 页面刷新/重连后恢复挂起的交互卡（与权限确认卡同一思路）
  useEffect(() => {
    let alive = true
    const poll = async () => {
      try {
        const r = await api.pendingInteractions()
        if (!alive) return
        const items = (r.pending || []).map((p) => p.detail).filter(Boolean)
        if (items.length) setInteractions((prev) => {
          const seen = new Set(prev.map((x) => x.request_id))
          return [...prev, ...items.filter((x) => !seen.has(x.request_id))]
        })
      } catch { /* 引擎未就绪时忽略 */ }
    }
    void poll()
    const timer = window.setInterval(() => { void poll() }, 5000)
    return () => { alive = false; window.clearInterval(timer) }
  }, [])

  // R10 计划三态审批：approve 批准并立即执行 / keep_planning 带反馈重规划 / refuse 终止
  const decidePlan = async (decision: 'approve' | 'keep_planning' | 'refuse', feedbackText = '') => {
    if (!planApproval) return
    let feedback = ''
    if (decision === 'keep_planning') {
      feedback = feedbackText.trim()
      // 没有意见时不弹原生 prompt，改为就地展开审批卡里的意见输入框
      if (!feedback) { setPlanFeedbackOpen(true); return }
      setPlanFeedbackOpen(false)
      setPlanFeedback('')
    }
    setPlanDecisionBusy(true)
    try {
      const r = await api.decidePlan(planApproval.id, decision, feedback)
      if (decision === 'approve') {
        // 批准即执行：否则会出现「已批准但不知道下一步」的悬空状态
        setToast('已批准，开始执行计划…')
        setTimeout(() => setToast(''), 2500)
        await runApprovedPlan(r.plan?.id || planApproval.id)
        return
      }
      if (decision === 'refuse') {
        setPlanApproval(null)
        setToast('已拒绝这份计划。')
      } else {
        // keep_planning：后端会重新生成，再次弹审批卡
        setPlanApproval(r.plan)
        setToast('已按你的意见重新规划，请审批新版。')
      }
      setTimeout(() => setToast(''), 2500)
      await refresh()
    } catch (e) {
      setStatus(`审批失败：${(e as Error).message}`)
    } finally {
      setPlanDecisionBusy(false)
    }
  }

  // R10 执行已批准计划（批准后自动执行；已批准计划也可手动触发，无需再发一轮消息）
  const runApprovedPlan = async (planId: string) => {
    setPlanDecisionBusy(true)
    try {
      setStatus('计划已批准，开始执行…')
      setPlanApproval(null)
      setPlanFeedbackOpen(false)
      setPlanFeedback('')
      await api.executePlan(planId, (e, d) => {
        // 复用主对话 SSE 处理逻辑的最小子集：plan_* 事件透传到状态栏
        if (e === 'plan_step_end') {
          setPlanProgress((prev) => ({
            ...prev,
            [Number(d.index) - 1]: d.skipped ? 'skipped' : d.ok ? 'done' : 'running',
          }))
        } else if (e === 'plan_step_start') {
          setPlanProgress((prev) => ({ ...prev, [Number(d.index) - 1]: 'running' }))
          setStatus(`执行步骤 ${d.index}/${d.total}：${String(d.title || '')}`)
        } else if (e === 'plan_done') {
          setStatus(String(d.text || '计划执行完成'))
        }
      })
    } catch (e) {
      setStatus(`执行失败：${(e as Error).message}`)
    } finally {
      setPlanDecisionBusy(false)
      await refresh()
    }
  }

  const cycleTaskStatus = async (t: Task) => {
    const next = t.status === 'active' ? 'paused' : t.status === 'paused' ? 'done' : 'active'
    await api.updateTask(t.id, { status: next })
    await refresh()
  }

  const removeTask = async (t: Task) => {
    const ok = await confirmDialog({
      title: `删除任务「${t.title}」？`,
      desc: '该任务下的全部会话、消息与文档归属会一并删除，此操作不可恢复。',
      okText: '删除任务', danger: true,
    })
    if (!ok) return
    try {
      const r = await api.deleteTask(t.id)
      setTasks(r.tasks)
      if (t.id === taskId) {
        setTaskId(r.tasks[0]?.id || '')
        applySid(''); writeSessionMessages('', () => []); setAttachments([])
      }
      await refresh()
      setToast('任务已删除')
      setTimeout(() => setToast(''), 3000)
    } catch (e) {
      setStatus(`删除任务失败：${(e as Error).message}`)
    }
  }

  const changeMode = async (m: string) => { await api.setMode(m); setMode(m) }
  const changeReasoning = async (r: string) => { await api.setReasoning(r); setReasoning(r) }

  const switchProfile = async (id: string) => {
    if (switchingProfile || id === profiles?.active) return
    setSwitchingProfile(true)
    setStatus(`切换到 ${id} …`)
    try {
      const r = await api.activateProfile(id)
      setProfiles((prev) => prev ? { ...prev, active: id } : prev)
      await refresh()
      if (r.connection && !r.connection.ok) {
        const text = r.note || `模型连接异常：${r.connection.error}`
        setStatus(text)
        setToast(text)
        setTimeout(() => setToast(''), 5000)
      } else {
        setStatus('已连接')
      }
    } catch (e) {
      setStatus(`切换失败：${(e as Error).message}`)
    } finally {
      setSwitchingProfile(false)
    }
  }

  // 打开设置中心前记录样式基线；未保存直接关闭时还原预览效果
  // showModel：模型运行入口为 true；侧栏设置入口不展示模型页签（避免与「模型运行」歧义）
  const openSettings = (tab: SettingsTab, showModel?: boolean) => {
    uiBaseline.current = ui
    const withModel = showModel !== undefined ? showModel : tab === 'model'
    // 记住上次页签：模型运行入口固定进模型页，其它入口优先回到上次停留的页
    const last = tab === 'model' ? null : readLastSettingsTab(withModel)
    setSettingsTab(last || tab)
    setSettingsShowModel(withModel)
    setSettingsOpen(true)
  }
  const invokeSkillSession = async (sessionId: string) => {
    setSettingsOpen(false)
    applySid(sessionId)
    setLoadingSession(true)
    try { await loadSessionMessages(sessionId) } finally { setLoadingSession(false) }
    setStatus('技能已就绪：输入内容即按该技能执行')
    taRef.current?.focus()
  }
  const closeSettings = () => {
    setUi(uiBaseline.current)
    setSettingsOpen(false)
  }
  const onSettingsSaved = (note: string) => {
    uiBaseline.current = ui
    setToast(note)
    setTimeout(() => setToast(''), 4000)
    void refresh()
  }

  const upload = async (file: File) => {
    setUploading((n) => n + 1)
    setComposerError('')
    setStatus(`解析 ${file.name} …`)
    try {
      // 文档以任务为维度存放：上传时归入当前任务
      const info = await api.upload(file, taskId)
      const enriched = { ...info, name: info.name || file.name }
      setAttachments((prev) => prev.some((a) => a.doc_id === info.doc_id) ? prev : [...prev, toAttachment(enriched)])
      setStatus(enriched.preflight?.over_limit
        ? `${file.name} 超限：${enriched.preflight.hint}`
        : `已加载 ${file.name} · 约 ${info.total_tokens} token，可直接问答`)
    } catch (e) {
      const msg = (e as Error).message
      setStatus(`解析失败：${msg}`)
      // 就地提示：上传失败的原因要出现在输入框旁，而不是只在顶栏闪一下
      setComposerError(`${file.name} 解析失败：${msg}`)
      // 网络层失败说明引擎可能没在运行：联动状态检测，挂出重连横幅并开始自动重试
      if (msg.includes('无法连接引擎')) void refresh()
    } finally {
      setUploading((n) => n - 1)
    }
  }

  /** 本任务文档弹层：拉取当前任务的文档（文档按任务维度存放）。 */
  const loadTaskDocs = async () => {
    setDocPickerLoading(true)
    try {
      const list = await api.documents(taskId)
      setDocPickerDocs(list.map((x) => ({
        ...(x as unknown as DocInfo),
        doc_id: String(x.doc_id || x.id || ''),
        name: String(x.name || '未命名文件'),
      })))
    } catch (e) {
      setComposerError(`文档列表加载失败：${(e as Error).message}`)
    } finally {
      setDocPickerLoading(false)
    }
  }

  const toggleDocPicker = () => {
    if (docPickerOpen) { setDocPickerOpen(false); return }
    setDocPickerOpen(true)
    void loadTaskDocs()
  }

  /** 把已存文档重新挂回附件（跨会话复用，不必重新上传）。 */
  const attachDoc = (d: DocInfo) => {
    setAttachments((prev) => (prev.some((a) => a.doc_id === d.doc_id) ? prev : [...prev, toAttachment(d)]))
  }

  /** 删除文档：同时移出附件，并清理库记录与解析文件。 */
  const removeDocFile = async (d: DocInfo) => {
    try {
      await api.deleteDocument(d.doc_id)
      setAttachments((prev) => prev.filter((a) => a.doc_id !== d.doc_id))
      setDocPickerDocs((prev) => prev.filter((x) => x.doc_id !== d.doc_id))
      setStatus(`已删除 ${d.name}`)
    } catch (e) {
      setComposerError(`删除失败：${(e as Error).message}`)
    }
  }

  const handleFiles = (files: FileList | File[]) => {
    for (const f of Array.from(files)) {
      const ok = /\.(pdf|docx?|pptx?|xlsx?|xlsm|txt|md|png|jpe?g|webp)$/i.test(f.name)
      if (ok) void upload(f)
      else {
        setStatus(`不支持的文件类型：${f.name}`)
        setComposerError(`不支持的文件类型：${f.name}`)
      }
    }
  }

  const onPaste = (e: ClipboardEvent<HTMLTextAreaElement>) => {
    const files = Array.from(e.clipboardData.items).filter((i) => i.kind === 'file').map((i) => i.getAsFile()).filter(Boolean) as File[]
    if (files.length) { e.preventDefault(); handleFiles(files); return }
    const text = e.clipboardData.getData('text')
    if (text.length > 2000) {
      e.preventDefault()
      void upload(new File([text], `粘贴文本-${new Date().toISOString().slice(11, 19).replace(/:/g, '')}.txt`, { type: 'text/plain' }))
      setStatus('长文本已转为附件，避免占用对话上下文')
    }
  }

  const onDrop = (e: DragEvent) => {
    e.preventDefault()
    setDropActive(false)
    if (e.dataTransfer.files.length) handleFiles(e.dataTransfer.files)
  }

  /** 按 request_id 更新任意消息里的执行卡片（决定提交可能在用户离开该会话后进行）。 */
  const updateToolByRequest = (rid: string, fn: (t: ToolCall) => ToolCall) => {
    const targetSid = ridSidRef.current[rid] ?? sidRef.current
    writeSessionMessages(targetSid, (prev) => prev.map((m) => ({
      ...m, tools: m.tools?.map((t) => (t.request_id === rid ? fn(t) : t)),
    })))
  }

  /** 提交危险命令的确认决定，服务端据此唤醒挂起的 SSE 流。 */
  const decide = async (rid: string, decision: PermissionDecision) => {
    if (!rid) return
    updateToolByRequest(rid, (t) => ({
      ...t, decided: true,
      status: decision === 'deny' || decision === 'cancel' ? 'denied' : 'running',
    }))
    pendingRef.current = pendingRef.current.filter((x) => x !== rid)
    if (!pendingRef.current.length) setWaitingSid('')
    try {
      await api.decidePermission(rid, decision)
      setStatus(decision === 'deny' ? '已拒绝，命令未执行' : '已批准，正在执行…')
    } catch (e) {
      updateToolByRequest(rid, (t) => ({
        ...t, decided: false, status: 'denied',
        output: [...(t.output || []), `提交决定失败：${(e as Error).message}`],
      }))
      setStatus('提交确认失败')
    }
  }

  const toggleTool = (cid: string) => {
    writeSessionMessages(sidRef.current, (prev) => prev.map((m) => ({
      ...m, tools: m.tools?.map((t) => t.call_id === cid ? { ...t, expanded: t.expanded === false } : t),
    })))
  }

  const stopGeneration = () => {
    const ids = [...pendingRef.current]
    pendingRef.current = []
    if (ids.length) void api.cancelPermissions(ids).catch(() => {})
    const runId = runIdRef.current
    if (runId) void api.cancelRun(runId).catch(() => {})
    abortRef.current?.abort()
  }

  /** 图片附件：转成 data URL，随消息送入多模态模型的 image_url 通道。 */
  const onPickImages = (files: FileList | null) => {
    if (!files) return
    Array.from(files).slice(0, Math.max(0, 4 - images.length)).forEach((f) => {
      if (!f.type.startsWith('image/')) return
      const reader = new FileReader()
      reader.onload = () => setImages((prev) => [...prev, String(reader.result)].slice(0, 4))
      reader.readAsDataURL(f)
    })
  }

  const send = async (preset?: string) => {
    const text = (preset ?? input).trim()
    if (!text) return
    // 生成中按 Enter 不再静默忽略，给出可执行的下一步
    if (busy) {
      setToast('正在生成回复：可点「停止」中断，或等本轮结束后再发送')
      setTimeout(() => setToast(''), 2500)
      return
    }
    // A3 守卫：模型未连接 / 无任务时禁止发送，并引导到对应入口
    if (!canChat) {
      if (guardHint?.action === 'model') { setStatus(guardHint.text); openSettings('model') }
      else if (guardHint) { setStatus(guardHint.text); setTaskModal({ title: '', goal: '', workspace: '', workspace_mode: 'create', requirement: '' }) }
      return
    }
    setInput('')
    setBusy(true)
    // 用户主动发送时回到会话底部，确保能看到自己这条与后续流式回复
    pinnedRef.current = true
    let currentSid = sid
    try {
      if (!currentSid) {
        const { id } = await api.createSession('新会话', taskId)
        currentSid = id
        applySid(id)
        await refresh()
      }
    } catch (e) {
      setStatus(`创建会话失败：${(e as Error).message}`)
      setBusy(false)
      return
    }
    const sentAttachments = [...attachments]
    const sentImages = [...images]
    const sentMentions = [...mentions]
    const sentWakeSkills = [...wakeSkills]
    const userId = newMsg('user', text, sentAttachments)
    if (sentMentions.length) userId.mentions = sentMentions
    const assistant = newMsg('assistant', '')
    assistant.streaming = true
    // 写入本轮所属会话的桶：即使用户中途切到别的会话，流式更新也不会丢
    writeSessionMessages(currentSid, (prev) => [...prev, userId, assistant])
    setRunningSid(currentSid)
    setAttachments([])
    setImages([])
    setMentions([])
    setWakeSkills([])
    setCmdMenu(null)

    const ctrl = new AbortController()
    abortRef.current = ctrl
    runIdRef.current = null
    const updateLast = (fn: (m: ChatMsg) => ChatMsg) => {
      writeSessionMessages(currentSid, (prev) => prev.map((m) => (m.id === assistant.id ? fn(m) : m)))
    }

    try {
      await api.chat(currentSid, text, sentAttachments.map((a) => a.doc_id), (event, data) => {
        if (event === 'start' && data.run_id) {
          runIdRef.current = String(data.run_id)
          updateLast((m) => ({ ...m, run_id: String(data.run_id) }))
        }
        else if (event === 'token') updateLast((m) => ({ ...m, content: m.content + String(data.text || '') }))
        else if (event === 'reasoning') updateLast((m) => ({ ...m, thinking: (m.thinking || '') + String(data.text || '') }))
        else if (event === 'permission_request') {
          const rid = String(data.request_id || '')
          if (rid && !pendingRef.current.includes(rid)) pendingRef.current.push(rid)
          if (rid) ridSidRef.current[rid] = currentSid
          setWaitingSid(currentSid)
          setStatus('等待你确认高危命令…')
          updateLast((m) => ({
            ...m,
            tools: [...(m.tools || []), {
              call_id: String(data.call_id || rid), name: String(data.name || 'bash'),
              status: 'confirm' as const, command: String(data.command || ''),
              title: String(data.title || '执行确认'), detail: String(data.detail || ''),
              danger: Boolean(data.danger), risk: String(data.risk || ''),
              reason: String(data.reason || ''), request_id: rid,
              cwd: String(data.cwd || ''), shell: String(data.shell || ''),
              timeout: Number(data.timeout || 180), args: data.args,
              output: [], expanded: true,
            }],
          }))
        }
        else if (event === 'tool_start') {
          const cid = String(data.call_id || '')
          if (cid) callArgsRef.current[cid] = (data.args || {}) as Record<string, unknown>
          setStatus(`执行工具 ${String(data.name)} …`)
          updateLast((m) => {
            const tools = [...(m.tools || [])]
            const idx = tools.findIndex((t) => t.call_id === cid)
            const patch: ToolCall = {
              call_id: cid, name: String(data.name || ''), status: 'running',
              command: String(data.command || ''), title: String(data.title || String(data.name)),
              detail: String(data.detail || ''), danger: Boolean(data.danger),
              risk: String(data.risk || ''), cwd: String(data.cwd || ''),
              shell: String(data.shell || ''), args: data.args,
              output: [], expanded: false,
            }
            if (idx >= 0) tools[idx] = { ...tools[idx], ...patch }
            else tools.push(patch)
            return { ...m, tools }
          })
        }
        else if (event === 'tool_output') {
          const cid = String(data.call_id || '')
          const line = clampLine(String(data.text ?? ''))
          updateLast((m) => ({
            ...m,
            tools: (m.tools || []).map((t) => t.call_id === cid
              ? {
                ...t,
                output: [...(t.output || []), line].slice(-400),
                // 记录累计行数（含被 400 行缓冲丢弃的部分），供折叠提示展示真实的省略量
                output_total: (t.output_total ?? (t.output?.length || 0)) + 1,
              } : t),
          }))
        }
        else if (event === 'tool_end') {
          const cid = String(data.call_id || '')
          const status: ToolCall['status'] = data.status === 'denied' ? 'denied' : 'done'
          const content = String(data.content || '')
          updateLast((m) => {
            const tools = [...(m.tools || [])]
            const idx = tools.findIndex((t) => t.call_id === cid)
            const patch: Partial<ToolCall> = {
              status, ok: Boolean(data.ok), meta: (data.meta as Record<string, unknown>) || {},
              duration_ms: Number(data.duration_ms || 0),
              command: String(data.command || ''), title: String(data.title || ''),
            }
            const allLines = content ? content.split('\n') : []
            const fallback = allLines.slice(0, 80).map((l) => clampLine(l))
            if (idx >= 0) {
              const cur = tools[idx]
              tools[idx] = {
                ...cur, ...patch,
                output: cur.output?.length ? cur.output : fallback,
                // 用完整 content 的行数校正累计行数，避免省略提示少算
                output_total: Math.max(cur.output_total || 0, allLines.length),
              }
              } else {
              tools.push({
                call_id: cid, name: String(data.name || ''), status,
                ok: Boolean(data.ok), meta: (data.meta as Record<string, unknown>) || {},
                duration_ms: Number(data.duration_ms || 0),
                command: String(data.command || ''), title: String(data.title || ''),
                output: fallback, output_total: allLines.length, expanded: false,
              })
            }
            return { ...m, tools }
          })
          // B2：写入/编辑成功 → 推导 diff（绿增红删）并自动展开右栏「改动」
          const tname = String(data.name || '')
          const targs = callArgsRef.current[cid] || {}
          if ((tname === 'write' || tname === 'edit') && Boolean(data.ok)) {
            const path = String(targs.path || (data.meta as Record<string, unknown> | undefined)?.path || '')
            if (path) {
              const added = tname === 'write'
                ? String(targs.content || '').split('\n').slice(0, 400).map((l) => clampLine(l, 2000))
                : String(targs.new || '').split('\n').slice(0, 400).map((l) => clampLine(l, 2000))
              const removed = tname === 'edit'
                ? String(targs.old || '').split('\n').slice(0, 200).map((l) => clampLine(l, 2000))
                : []
              setDiffs((prev) => [...prev.slice(-9), { path, kind: tname as 'write' | 'edit', added, removed, at: Date.now() }])
              setPanelTab('diff')
              // 用户手动收起过面板时只切页签，不再强行弹出（避免把正在阅读的对话挤窄）
              if (!panelDismissedRef.current) setPanelOpen(true)
            }
          }
          // B2：终端回看——bash 命令与输出留存
          if (tname === 'bash') {
            setTerminal((prev) => [...prev.slice(-19), {
              command: String(data.command || targs.command || ''),
              lines: String(data.content || '').split('\n').slice(-200).map((l) => clampLine(l)),
              ok: Boolean(data.ok), at: Date.now(),
            }])
          }
        }
        else if (event === 'notice') {
          const txt = String(data.text || '')
          setStatus(txt)
          // B4：从 agent 汇报中识别「步骤 N」，联动规划进度条
          const mm = txt.match(/步骤\s*(\d+)/)
          if (mm) setPlanProgress((prev) => ({ ...prev, [Number(mm[1]) - 1]: 'running' }))
        }
        else if (event === 'review') {
          // F-44 任务完成复核：结果挂在助手消息上展示
          updateLast((m) => ({
            ...m,
            review: {
              met: typeof data.met === 'boolean' ? data.met : null,
              summary: String(data.summary || ''),
              gaps: Array.isArray(data.gaps) ? (data.gaps as string[]).map(String) : [],
            },
          }))
        }
        else if (event === 'plan_start' || event === 'plan_step_start' ||
                 event === 'plan_step_end' || event === 'plan_done') {
          const label = event === 'plan_start' ? String(data.text || '')
            : event === 'plan_step_start' ? `步骤 ${data.index}/${data.total}：${String(data.title || '')}`
            : event === 'plan_step_end' ? `步骤 ${data.index} ${data.ok ? '完成' : '失败'}`
            : String(data.text || '')
          setStatus(`计划 · ${label}`)
          // R10：步骤进度联动（含 skipped 断点续跑标记）
          if (event === 'plan_step_start') {
            setPlanProgress((prev) => ({ ...prev, [Number(data.index) - 1]: 'running' }))
          } else if (event === 'plan_step_end') {
            const idx = Number(data.index) - 1
            setPlanProgress((prev) => ({
              ...prev,
              [idx]: data.skipped ? 'skipped' : data.ok ? 'done' : 'running',
            }))
          }
        }
        else if (event === 'plan_generated' || event === 'plan_awaiting_approval') {
          // R10：后端首轮对话生成计划后直接弹审批卡，等用户 approve / keep_planning / refuse。
          // plan_generated 是新生成的；plan_awaiting_approval 是已有待审批计划的提醒。
          const pv = data.plan as PlanView | undefined
          if (pv) {
            // 新计划进来时收起上一版的意见输入，避免残留内容
            setPlanFeedbackOpen(false)
            setPlanFeedback('')
            setPlanApproval(pv)
            setStatus(String(data.text || (event === 'plan_generated' ? '已生成计划，请审批' : '已有待审批计划')))
          }
        }
        else if (event === 'interaction_request') {
          // R17：模型 ask_user 挂起，等用户答复。不设超时，取消走「取消」按钮。
          const req = data as unknown as InteractionRequest
          if (req && req.request_id) {
            setInteractions((prev) => (
              prev.some((x) => x.request_id === req.request_id) ? prev : [...prev, req]
            ))
            setStatus('助手正在等你确认…')
          }
        }
        else if (event === 'step_start') {
          const idx = Number(data.index), total = Number(data.total)
          setStatus(`文档分步处理 ${idx}/${total}：${String(data.preview || '')}`)
          updateLast((m) => ({
            ...m,
            steps: [...(m.steps || []), {
              index: idx, total, preview: String(data.preview || ''),
              tokens: Number(data.tokens || 0), status: 'running' as const,
            }],
          }))
        }
        else if (event === 'step_end') {
          const idx = Number(data.index)
          updateLast((m) => ({
            ...m,
            steps: (m.steps || []).map((s) => s.index === idx
              ? { ...s, status: 'done' as const, summary: String(data.summary || '') } : s),
          }))
        }
        else if (event === 'error') {
          const text = String(data.text || '助手回复异常')
          updateLast((m) => ({
            ...m,
            content: m.content ? `${m.content}\n\n> ⚠ ${text}` : text,
            error: true,
            streaming: false,
          }))
          setStatus(`回复异常：${text}`)
        }
        else if (event === 'final') {
          const u = data.usage as UsageInfo | undefined
          if (u) setUsage(u)
          if (data.budget) setBudget((prev) => prev ? { ...prev, breakdown: data.budget as typeof prev.breakdown } : prev)
        }
      }, ctrl.signal, taskId, sentImages, sentMentions, sentWakeSkills)
      updateLast((m) => ({ ...m, streaming: false }))
      setStatus('就绪')
      setSessionStates((prev) => ({ ...prev, [currentSid]: 'ok' }))
      // B4：本轮正常结束，进行中的规划步骤标记完成
      setPlanProgress((prev) => {
        const next: typeof prev = { ...prev }
        for (const k of Object.keys(next)) if (next[Number(k)] === 'running') next[Number(k)] = 'done'
        return next
      })
      await refresh()
    } catch (e) {
      const ids = [...pendingRef.current]
      pendingRef.current = []
      if (ids.length) void api.cancelPermissions(ids).catch(() => {})
      const aborted = (e as Error).message.includes('abort')
      const msg = aborted ? '已停止生成' : `请求失败：${(e as Error).message}`
      // 用户主动停止不是错误：只标记 stopped（中性提示），不套用错误样式
      updateLast((m) => (aborted
        ? { ...m, streaming: false, stopped: true, content: m.content || msg }
        : { ...m, streaming: false, content: m.content || msg, error: true }))
      if (!aborted) setSessionStates((prev) => ({ ...prev, [currentSid]: 'error' }))
      setStatus(aborted ? '已停止生成' : '请求失败')
    } finally {
      pendingRef.current = []
      setBusy(false)
      // 本轮结束：清掉运行中 / 待审批标记，侧栏状态点回到历史结果
      setRunningSid('')
      setWaitingSid('')
      abortRef.current = null
      runIdRef.current = null
    }
  }

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    // B3：命令菜单键盘导航（/ 与 @ 触发时优先消费按键）
    if (cmdMenu && menuItems.length) {
      if (e.key === 'ArrowDown') {
        e.preventDefault()
        setCmdMenu({ ...cmdMenu, index: (cmdMenu.index + 1) % menuItems.length })
        return
      }
      if (e.key === 'ArrowUp') {
        e.preventDefault()
        setCmdMenu({ ...cmdMenu, index: (cmdMenu.index - 1 + menuItems.length) % menuItems.length })
        return
      }
      if (e.key === 'Escape') { setCmdMenu(null); return }
      const shouldPick = e.key === 'Enter' && !e.nativeEvent.isComposing
        && (ui.send_with === 'enter' ? !e.shiftKey && !e.ctrlKey && !e.metaKey : e.ctrlKey || e.metaKey)
      if (shouldPick) {
        e.preventDefault()
        const item = menuItems[cmdMenu.index]
        if (item) {
          if (cmdMenu.kind === 'slash') void runSlashCommand(item.value)
          else pickMention(item)
        }
        return
      }
    }
    if (e.key !== 'Enter' || e.nativeEvent.isComposing) return
    const ctrl = e.ctrlKey || e.metaKey
    const shouldSend = ui.send_with === 'enter' ? (!e.shiftKey && !ctrl) : ctrl
    if (shouldSend) { e.preventDefault(); void send() }
  }

  const copyMessage = async (m: ChatMsg) => {
    try {
      await navigator.clipboard.writeText(m.content)
      writeSessionMessages(sidRef.current, (prev) => prev.map((x) => x.id === m.id ? { ...x, copied: true } : x))
      setTimeout(() => writeSessionMessages(sidRef.current,
        (prev) => prev.map((x) => x.id === m.id ? { ...x, copied: false } : x)), 1500)
    } catch { setStatus('复制失败，请手动选择文本') }
  }

  const budgetTitle = useMemo(() => {
    const bd = budget?.breakdown
    if (!bd) return `上下文 ${usage.used}/${usage.total}`
    if (bd.mode === 'large') return `大模型原生上下文 ${bd.context_window}（不做预算限制）`
    const roles = Object.entries(bd.by_role || {})
      .filter(([, v]) => v > 0)
      .map(([k, v]) => `${k} ${v}`)
      .join(' / ')
    const factor = bd.calibration_factor !== 1 ? ` · 校准×${bd.calibration_factor}` : ''
    return [
      `可用输入 ${bd.available_input}（窗口 ${bd.context_window} − 输出预留 ${bd.output_reserve} − 工具 ${bd.tool_schema_tokens} − 安全边际 ${bd.safety_margin}）`,
      `本次占用 ${bd.input_tokens} · 余量 ${bd.headroom} · ${roles}${factor}`,
    ].join('\n')
  }, [budget, usage])

  const currentTask = tasks.find((t) => t.id === taskId)

  /**
   * 上手示例只填入输入框：不直接发送，也不覆盖已有草稿（有内容时换行追加）。
   * 需要工作目录的示例会给一句提示，但仍允许先填后改。
   */
  const fillExample = (ex: { text: string; needTask?: boolean }) => {
    setInput((prev) => {
      const base = prev.replace(/\s+$/, '')
      return base ? `${base}\n${ex.text}` : ex.text
    })
    if (ex.needTask && !currentTask?.workspace) {
      setToast('这个示例需要工作目录：先在「新建任务」里选一个工作区，效果更好')
      setTimeout(() => setToast(''), 4000)
    }
    requestAnimationFrame(() => {
      const el = taRef.current
      if (!el) return
      el.focus()
      el.setSelectionRange(el.value.length, el.value.length)
    })
  }

  /* ---- A3 输入守卫：模型可用 + 存在任务，否则禁用输入并给出下一步引导 ---- */
  const modelReady = !!profile
  const hasTask = tasks.length > 0
  const canChat = modelReady && hasTask
  const guardHint = !modelReady
    ? { text: '未连接模型：先到设置中心连接本地或云端模型', action: 'model' as const }
    : !hasTask
      ? { text: '还没有任务：新建任务并指定工作目录后开始对话', action: 'task' as const }
      : null

  /* ---- A1 权限档位：输入区常驻指示与快捷切换 ---- */
  const PRESETS: Record<string, { label: string; desc: string; cls: string }> = {
    readonly: { label: '只读保护', desc: '仅允许读取与查看，所有写操作与命令执行都会被拦截', cls: 'ro' },
    workspace_write: { label: '工作区内写入', desc: '可在任务工作目录内读写文件；危险命令需人工确认（推荐）', cls: 'ws' },
    full_access: { label: '完全访问', desc: '可读写全机任意路径并执行命令；仅在你完全信任任务时使用', cls: 'fa' },
  }
  const changePreset = async (preset: string) => {
    setPermMenuOpen(false)
    if (preset === env?.permission_preset) return
    if (preset === 'full_access') {
      const ok = await confirmDialog({
        title: '开启完全访问权限？',
        desc: 'agent 将可以读写全机任意路径并执行命令，请仅在完全信任当前任务时使用。',
        okText: '开启完全访问', danger: true,
      })
      if (!ok) return
    }
    try {
      setEnv(await api.setPermission(preset))
      setToast(`权限已切换：${PRESETS[preset]?.label || preset}`)
      setTimeout(() => setToast(''), 2500)
    } catch (e) {
      setStatus(`权限切换失败：${(e as Error).message}`)
      setToast(`权限切换失败：${(e as Error).message}`)
      setTimeout(() => setToast(''), 3000)
    }
  }

  const taskSessions = useMemo(() => sessions.filter((s) => (s.task_id || 'task_default') === taskId), [sessions, taskId])
  const filteredSessions = useMemo(() => taskSessions.filter((s) => (s.title || s.id).toLowerCase().includes(search.toLowerCase())), [taskSessions, search])
  const groups = useMemo(() => {
    const g: Record<string, Session[]> = {}
    filteredSessions.forEach((s) => { const k = timeGroup(s.updated_at); (g[k] ||= []).push(s) })
    return g
  }, [filteredSessions])

  /* ---- B3 斜杠命令面板（F-13）+ 技能 / 唤醒（F-14b）---- */
  const SLASH_COMMANDS: Array<{ cmd: string; value: string; label: string; hint: string }> = [
    { cmd: '/plan', value: '/plan', label: '重新生成任务规划', hint: '基于需求描述重出目标 / 步骤 / 验收标准' },
    { cmd: '/compact', value: '/compact', label: '压缩会话历史', hint: '旧消息生成摘要，保留最近几条（上下文立减）' },
    { cmd: '/permission', value: '/permission', label: '权限与沙箱设置', hint: '打开设置中心「权限与沙箱」页签' },
    { cmd: '/clear', value: '/clear', label: '清空上下文（新会话）', hint: '新建会话开始，旧会话仍可回看' },
  ]

  const loadSkillOptions = useCallback(async () => {
    try { setSkillOptions(await api.skills()) } catch { /* 忽略 */ }
  }, [])

  // 斜杠菜单项：内置命令 + 技能（输入 /skill 前缀即可唤醒）
  const slashItems = useMemo(() => {
    const skillCmds = skillOptions
      .filter((s) => s.enabled !== false)
      .map((s) => ({ cmd: '/' + s.id, value: 'skill:' + s.id, label: '技能 · ' + s.name, hint: s.description }))
    return [...SLASH_COMMANDS, ...skillCmds]
  }, [skillOptions])

  const runSlashCommand = async (cmd: string) => {
    if (cmd.startsWith('skill:')) {
      const id = cmd.slice(6)
      setCmdMenu(null)
      setWakeSkills((prev) => (prev.includes(id) ? prev : [...prev, id]))
      const name = skillOptions.find((s) => s.id === id)?.name || id
      setToast(`技能「${name}」已唤醒，下一条消息生效`)
      setTimeout(() => setToast(''), 2500)
      return
    }
    setInput('')
    setCmdMenu(null)
    if (cmd === '/plan') {
      if (!taskId) { setStatus('先选择或新建一个任务'); return }
      setPlanGenerating(true)
      try {
        await api.generateTaskPlan(taskId)
        setToast('规划已重新生成')
        setTimeout(() => setToast(''), 2000)
        await refresh()
      } catch (e) {
        setStatus(`生成规划失败：${(e as Error).message}`)
      } finally {
        setPlanGenerating(false)
      }
    } else if (cmd === '/compact') {
      if (!sid) { setStatus('先选择一个会话'); return }
      setStatus('压缩会话历史中…')
      try {
        const r = await api.compactSession(sid)
        setToast(r.compacted ? `已压缩历史：保留 ${r.kept} 条` : (r.note || '历史较少，无需压缩'))
        setTimeout(() => setToast(''), 3000)
        const msgs = await api.messages(sid)
        writeSessionMessages(sid, () => msgs.map((m) => newMsg(m.role as ChatMsg['role'], m.content)))
        setStatus('就绪')
      } catch (e) {
        setStatus(`压缩失败：${(e as Error).message}`)
      }
    } else if (cmd === '/permission') {
      openSettings('permission')
    } else if (cmd === '/clear') {
      void newTaskSession()
    }
  }

  /* ---- B3 @ 上下文引用（F-14）：技能 / 工作区文件 + 任务记忆 ---- */
  const loadAtItems = async () => {
    const items: Array<{ label: string; sub: string; value: string }> = []
    void loadSkillOptions()
    for (const s of skillOptions.filter((x) => x.enabled !== false)) {
      items.push({ label: s.name, sub: '技能', value: 'skill:' + s.id })
    }
    try {
      const r = await api.fsList(currentTask?.workspace || '', taskId)
      for (const e of (r.entries || []).slice(0, 60)) {
        items.push({ label: e.name, sub: e.dir ? '目录' : `${e.mtime || '文件'}`, value: e.path })
      }
    } catch { /* 工作目录不可用时仅提供记忆条目 */ }
    try {
      const mems = await api.taskMemories(taskId)
      for (const m of mems.slice(0, 10)) {
        items.push({ label: m.content.slice(0, 48), sub: m.source === 'auto' ? '任务记忆 · 自动' : '任务记忆 · 手动', value: m.content })
      }
    } catch { /* 忽略 */ }
    setAtItems(items)
  }

  const pickMention = (item: { value: string }) => {
    if (item.value.startsWith('skill:')) {
      const id = item.value.slice(6)
      setWakeSkills((prev) => (prev.includes(id) ? prev : [...prev, id]))
      setCmdMenu(null)
      return
    }
    setInput((cur) => cur.replace(/@[^@\s]*$/, '').trimEnd())
    setMentions((prev) => (prev.includes(item.value) ? prev : [...prev, item.value]))
    setCmdMenu(null)
  }

  // 输入变化：检测斜杠命令与 @ 引用触发
  const onInputChange = (v: string) => {
    setInput(v)
    if (v.startsWith('/') && !v.includes(' ')) {
      void loadSkillOptions()
      setCmdMenu({ kind: 'slash', query: v.slice(1).toLowerCase(), index: 0 })
      return
    }
    const at = v.match(/@([^@\s]*)$/)
    if (at && canChat) {
      setCmdMenu({ kind: 'at', query: at[1].toLowerCase(), index: 0 })
      void loadAtItems()
    } else {
      setCmdMenu(null)
    }
  }

  const slashFiltered = cmdMenu?.kind === 'slash'
    ? slashItems.filter((c) => c.cmd.slice(1).startsWith(cmdMenu.query) || c.label.toLowerCase().includes(cmdMenu.query))
    : []
  const atFiltered = cmdMenu?.kind === 'at'
    ? atItems.filter((i) => i.label.toLowerCase().includes(cmdMenu.query) || i.value.toLowerCase().includes(cmdMenu.query)).slice(0, 12)
    : []
  const menuItems = cmdMenu?.kind === 'slash' ? slashFiltered : atFiltered

  // B4 规划步骤数据（当前任务的规划）
  const planSteps = useMemo(() => {
    const steps = currentTask?.meta?.plan?.steps
    if (!steps?.length) return []
    return steps.filter((s) => s?.title).map((s) => ({ title: s.title, detail: s.detail }))
  }, [currentTask])

  // B5 遥测条数据
  const turnCount = messages.filter((m) => m.role === 'user').length
  const telemetryText = [
    `第 ${turnCount} 轮`,
    `上下文 ${usage.used}/${usage.total} tok`,
    `占用 ${Math.round(usage.ratio * 100)}%`,
    profile?.model_id || '未连接模型',
  ].join(' · ')

  // 发送快捷键提示跟随「交互习惯」设置，避免提示与实际行为不一致
  const sendKey = ui.send_with === 'enter' ? 'Enter' : 'Ctrl+Enter'
  const newlineKey = ui.send_with === 'enter' ? 'Shift+Enter' : 'Enter'
  const sendHint = `${sendKey} 发送，${newlineKey} 换行`
  // 顶栏状态点：按错误 / 待处理 / 运行中 / 正常四态着色，代替恒亮的绿点
  const statusLevel: 'ok' | 'busy' | 'warn' | 'error' = engineDead
    ? 'error'
    : /失败|异常|错误|拒绝|超时|不可用/.test(status)
      ? 'error'
      : /等待|待你|请先|需要你|需确认/.test(status)
        ? 'warn'
        : busy || /正在|…/.test(status)
          ? 'busy'
          : 'ok'

  return (
    <div className="app"
      data-theme={ui.theme} data-accent={ui.accent} data-density={ui.density}
      style={{
        '--font-scale': String(ui.font_scale / 100),
        '--sidebar-w': `${ui.sidebar_width}px`,
        '--panel-w': `${ui.panel_width ?? 400}px`,
      } as CSSProperties}
      onDragOver={(e) => { e.preventDefault(); setDropActive(true) }} onDragLeave={(e) => {
      if (!e.currentTarget.contains(e.relatedTarget as Node)) setDropActive(false)
    }} onDrop={onDrop}>

      {/* 左侧会话栏 */}
      <aside className="sidebar">
        <div className="brand">
          <img src={LOGO} alt="" className="brand-logo" />
          <div className="brand-text">
            <strong>SparrowWork</strong>
            <span title={config?.engine_data_dir ? `引擎数据目录：${config.engine_data_dir}` : undefined}>
              本地 Code Agent{shellVersion || config?.engine_version ? ` · v${shellVersion || config?.engine_version}` : ''}
            </span>
          </div>
          {/* 引擎连接状态常驻指示：绿色=已连接，红色=未连接（诊断信息见 data/logs/shell.log） */}
          <span
            className={`engine-dot ${engineDead ? 'off' : 'on'}`}
            title={engineDead
              ? '引擎未连接（127.0.0.1:8765），正在自动重试；诊断日志：data/logs/shell.log'
              : `引擎已连接（127.0.0.1:8765）${config?.engine_version ? ` · 引擎 v${config.engine_version}` : ''}`}
          >
            <i />{engineDead ? '未连接' : '已连接'}
          </span>
        </div>
        {/* 任务区 */}
        <div className="task-head">
          <span>任务 <em>{tasks.length}</em></span>
          <button className="task-new" title="新建任务" disabled={busy}
            onClick={() => setTaskModal({ title: '', goal: '', workspace: '', workspace_mode: 'create', requirement: '' })}>
            <Icon name="plus" size={14} /> 新建任务
          </button>
        </div>
        <div className="task-scroll">
          {tasks.map((t) => (
            <div key={t.id} className={`task-row ${t.id === taskId ? 'active' : ''}`}
              role="button" tabIndex={0} aria-current={t.id === taskId}
              onClick={() => void openTask(t.id)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); void openTask(t.id) }
              }}>
              <span className={`task-status ${t.status}`} title={t.status === 'active' ? '进行中' : t.status === 'paused' ? '已暂停' : '已完成'} />
              <span className="task-info">
                <b title={t.title}>{t.title}</b>
                <small title={t.workspace ? `工作路径：${t.workspace}` : ''}>
                  {t.workspace ? `📁 ${t.workspace.replace(/[\\/]+$/, '')}` : (t.goal || '暂无目标描述')} · {t.session_count} 会话
                </small>
              </span>
              <span className="task-actions">
                <button className="task-mini" title="详情（规划 / 记忆）"
                  onClick={(e) => { e.stopPropagation(); void openTaskDetail(t) }}>
                  <Icon name="layers" size={12} />
                </button>
                <button className="task-mini" title="切换状态（进行中→暂停→完成）"
                  onClick={(e) => { e.stopPropagation(); void cycleTaskStatus(t) }}>
                  <Icon name={t.status === 'done' ? 'check' : 'bolt'} size={12} />
                </button>
                <button className="task-mini" title="编辑任务"
                  onClick={(e) => {
                    e.stopPropagation()
                    setTaskModal({
                      id: t.id, title: t.title, goal: t.goal,
                      workspace: t.workspace || '',
                      workspace_mode: t.workspace ? 'existing' : 'inherit',
                      requirement: t.meta?.requirement || '',
                    })
                  }}>
                  <Icon name="pencil" size={12} />
                </button>
                <button className="task-mini danger" title="删除任务"
                  onClick={(e) => { e.stopPropagation(); void removeTask(t) }}>
                  <Icon name="trash" size={12} />
                </button>
              </span>
            </div>
          ))}
        </div>

        {/* 当前任务的会话区 */}
        <div className="session-head">
          <span>会话 <em>{taskSessions.length}</em></span>
          <button className="session-new" title="在当前任务下新建会话" disabled={busy}
            onClick={() => void newTaskSession()}><Icon name="plus" size={14} /></button>
        </div>
        <div className="search-box">
          <Icon name="search" size={15} />
          <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="搜索会话…" />
        </div>
        <div className="session-scroll">
          {Object.entries(groups).map(([label, items]) => (
            <div key={label} className="session-group">
              <div className="group-label">{label}</div>
              {items.map((s) => (
                <div key={s.id} className={`session-row ${s.id === sid ? 'active' : ''}`}
                  role="button" tabIndex={0} aria-current={s.id === sid}
                  onClick={() => void openSession(s.id)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); void openSession(s.id) }
                  }}>
                  {/* A2 状态点：待审批 > 运行中 > 上轮失败/完成（运行中按会话 id 判定，切走也能看到） */}
                  {(() => {
                    const waiting = waitingSid === s.id
                    const running = runningSid === s.id && !waiting
                    const st = waiting ? 'pending' : running ? 'running' : (sessionStates[s.id] || '')
                    const tip = { pending: '等待审批确认', running: '执行中', ok: '上轮已完成', error: '上轮执行失败' }[st]
                    return st ? <span className={`sess-dot ${st}`} title={tip} /> : <Icon name="chat" size={15} />
                  })()}
                  <span className="session-title">{s.title || '未命名会话'}</span>
                  <button className="row-del" title="删除会话" onClick={(e) => { e.stopPropagation(); void removeSession(s.id) }}>
                    <Icon name="trash" size={13} />
                  </button>
                </div>
              ))}
            </div>
          ))}
          {!filteredSessions.length && <div className="side-empty">该任务还没有会话<br /><span>点上方 + 新建</span></div>}
        </div>
        <div className="side-foot">
          {/* 模型状态只读指示：连接/切换入口统一在顶栏模型按钮，避免同一入口出现两次 */}
          <div className="side-model static" title="当前模型状态；连接、切换与超时设置请在顶部模型按钮操作">
            <div className="side-model-dot" />
            <div className="side-model-info">
              <strong title={profile?.model_id || '未连接'}>{profile?.model_id || '未连接'}</strong>
              <span>{profile?.is_multimodal ? '多模态' : '纯文本'} · {mode === 'large' ? '原生上下文' : '精算上下文'}</span>
            </div>
            <span className={`side-model-state ${profile ? 'on' : 'off'}`}>{profile ? '已连接' : '未连接'}</span>
          </div>
          <button className="side-settings" title="设置（样式 · 画像 · 扩展 · 权限）" onClick={() => openSettings('appearance', false)}>
            <Icon name="settings" size={14} /> 设置 <Icon name="chevron" size={13} />
          </button>
          <div className="side-foot-hint">本地运行 · 数据不出机器</div>
        </div>
      </aside>

      {/* 中间对话区 */}
      <main className="main">
        <header className="topbar">
          <div className="top-title">
            <span className={`top-dot ${statusLevel}`} title={status} />
            {currentTask && (
              <span className="top-task" title={currentTask.goal || currentTask.title}>
                <b>{currentTask.title}</b>
                <em className={`task-status ${currentTask.status}`} />
              </span>
            )}
            <span className="top-status">{status}</span>
          </div>
          {/* B1：对话 / 轨迹 双视图切换 */}
          <div className="view-switch">
            <button className={view === 'chat' ? 'on' : ''} onClick={() => setView('chat')}>对话</button>
            <button className={view === 'trace' ? 'on' : ''} onClick={() => setView('trace')}>轨迹</button>
          </div>
          <div className="top-controls">
            <div className="model-switch">
              <button className="model-trigger" title="打开模型设置"
                onClick={() => openSettings('model')}>
                <Icon name={profiles?.active && profiles.active !== 'local' ? 'cloud' : 'cpu'} size={15} />
                <span>{profile?.model_id || '选择模型'}</span>
              </button>
              <button className="model-switch-more" title="切换模型档案"
                onClick={() => setProfileMenuOpen((v) => !v)}>
                <Icon name="chevron" size={13} />
              </button>
              {profileMenuOpen && profiles && (
                <>
                  <div className="menu-mask" onClick={() => setProfileMenuOpen(false)} />
                  <div className="profile-menu">
                    <div className="pm-title">切换模型档案</div>
                    {Object.entries(profiles.profiles).map(([id, p]) => (
                      <button key={id}
                        className={`pm-item ${id === profiles.active ? 'on' : ''}`}
                        disabled={switchingProfile}
                        onClick={() => { void switchProfile(id); setProfileMenuOpen(false) }}>
                        <Icon name={id === 'local' ? 'cpu' : 'cloud'} size={14} />
                        <span><b>{p.name}</b><small>{p.model.model_id}</small></span>
                        {id === profiles.active && <Icon name="check" size={13} />}
                      </button>
                    ))}
                    <div className="pm-divider" />
                    <button className="pm-item" onClick={() => { setProfileMenuOpen(false); openSettings('model') }}>
                      <Icon name="settings" size={14} /><span><b>管理 / 新增档案</b><small>联网大模型 · API Key</small></span>
                    </button>
                  </div>
                </>
              )}
            </div>
            <button className="icon-btn" title="计划与高级能力（Plan / 账本 / 子代理 / 沙箱）"
              onClick={() => setAdvancedOpen(true)}><Icon name="wrench" size={16} /></button>
            {persona?.avatar && (
              <button className="topbar-avatar" title={`${persona.name || '我'} · 点击编辑画像`}
                onClick={() => openSettings('persona')}>
                {persona.avatar.startsWith('data:image/')
                  ? <img src={persona.avatar} alt="" />
                  : <span className="avatar-emoji">{persona.avatar}</span>}
              </button>
            )}
            <button className="icon-btn" title="设置（样式 · 画像 · 扩展 · 权限）" onClick={() => openSettings('appearance', false)}>
              <Icon name="settings" size={16} />
            </button>
            {/* 更多：模式 / 推理等低频参数收进菜单，顶栏只留主操作 */}
            <div className="more-wrap">
              <button className={`icon-btn ${moreMenuOpen ? 'on' : ''}`} title="更多（运行模式 / 推理）"
                onClick={() => setMoreMenuOpen((v) => !v)}>
                <Icon name="dots" size={16} />
              </button>
              {moreMenuOpen && (
                <>
                  <div className="menu-mask" onClick={() => setMoreMenuOpen(false)} />
                  <div className="profile-menu more-menu">
                    <div className="pm-title">运行参数</div>
                    <label className="ctl ctl-block">模式
                      <select value={mode} onChange={(e) => void changeMode(e.target.value)}>
                        <option value="auto">自动</option><option value="small">小模型精算</option><option value="large">大模型原生</option>
                      </select>
                    </label>
                    <label className="ctl ctl-block">推理
                      <select value={reasoning} onChange={(e) => void changeReasoning(e.target.value)}>
                        <option value="off">关闭</option><option value="auto">自动</option><option value="on">开启</option>
                      </select>
                    </label>
                    <div className="more-hint">上下文占用与轮数见输入框下方遥测条</div>
                  </div>
                </>
              )}
            </div>
            <button className={`icon-btn ${panelOpen ? 'on' : ''}`} title={panelOpen ? '收起产物面板' : '产物面板（文件 / 预览 / 改动 / 终端）'}
              onClick={() => setPanelOpen((v) => {
                const next = !v
                // 记住用户的显式选择：收起后不再被写文件事件自动弹开
                panelDismissedRef.current = !next
                return next
              })}><Icon name="folder" size={16} /></button>
          </div>
        </header>

        {/* B4：规划步骤进度条（任务有规划时显示，随执行勾选） */}
        {view === 'chat' && planSteps.length > 0 && (
          <PlanProgress steps={planSteps} progress={planProgress} busy={busy}
            onOpenTask={() => { if (currentTask) void openTaskDetail(currentTask) }} />
        )}
        {/* R10：计划审批卡——后端在首轮对话生成 plan_generated 后弹出 */}
        {view === 'chat' && planApproval && (
          <div className="plan-approval-card" role="dialog" aria-label="计划审批">
            <div className="pa-header">
              <Icon name="wrench" size={16} />
              <b>计划待审批</b>
              <span className="pa-status">状态：{planApproval.status}</span>
              <button className="icon-btn" title="关闭（稍后仍可在任务详情里审批）"
                onClick={() => { setPlanApproval(null); setPlanFeedbackOpen(false); setPlanFeedback('') }}>
                <Icon name="close" size={14} />
              </button>
            </div>
            <pre className="pa-content">{planApproval.human_readable || planApproval.content}</pre>
            <div className="pa-actions">
              <button className="btn primary" disabled={planDecisionBusy}
                onClick={() => void decidePlan('approve')}>
                ✓ 批准并执行
              </button>
              <button className="btn" disabled={planDecisionBusy}
                onClick={() => setPlanFeedbackOpen((v) => !v)}>
                ✎ 要求重新规划
              </button>
              <button className="btn danger" disabled={planDecisionBusy}
                onClick={() => void decidePlan('refuse')}>
                ✕ 拒绝
              </button>
              <button className="btn ghost" disabled={planDecisionBusy || planApproval.status !== 'approved'}
                title={planApproval.status === 'approved'
                  ? '直接执行这份已批准的计划'
                  : '仅对已批准的计划可用；点「批准并执行」会直接开始执行'}
                onClick={() => void runApprovedPlan(planApproval.id)}>
                ▶ 立即执行
              </button>
            </div>
            {planFeedbackOpen && (
              <div className="pa-feedback">
                <textarea autoFocus rows={2} value={planFeedback}
                  onChange={(e) => setPlanFeedback(e.target.value)}
                  placeholder="说明这份计划要怎么改，例如：步骤 2 先输出清单再落表，验收标准补上字数上限" />
                <div className="pa-feedback-actions">
                  <button className="btn ghost sm"
                    onClick={() => { setPlanFeedbackOpen(false); setPlanFeedback('') }}>取消</button>
                  <button className="btn primary sm" disabled={!planFeedback.trim() || planDecisionBusy}
                    onClick={() => void decidePlan('keep_planning', planFeedback)}>
                    提交意见并重新规划
                  </button>
                </div>
              </div>
            )}
          </div>
        )}
        {/* R17：交互卡——模型 ask_user 时挂起，等用户选择/输入/取消 */}
        {view === 'chat' && interactions.map((req) => (
          <div key={req.request_id} className="plan-approval-card interaction-card" role="dialog"
            aria-label="助手提问">
            <div className="pa-header">
              <Icon name="wrench" size={16} />
              <b>助手需要你确认</b>
              <span className="pa-status">等待答复</span>
            </div>
            {req.context && <pre className="pa-content ic-context">{req.context}</pre>}
            <div className="ic-question">{req.question}</div>
            <div className="pa-actions ic-options">
              {req.options.map((opt) => (
                <button key={opt} className="btn" disabled={interactionBusy === req.request_id}
                  onClick={() => void answerInteraction(req, opt)}>{opt}</button>
              ))}
              {req.allow_input && (
                <div className="ic-input-row">
                  <input value={interactionInput[req.request_id] || ''}
                    placeholder="输入你的答复…"
                    onChange={(e) => setInteractionInput((v) => ({ ...v, [req.request_id]: e.target.value }))} />
                  <button className="btn primary"
                    disabled={interactionBusy === req.request_id || !(interactionInput[req.request_id] || '').trim()}
                    onClick={() => void answerInteraction(
                      req, interactionInput[req.request_id] || '',
                      interactionInput[req.request_id] || '')}>
                    提交
                  </button>
                </div>
              )}
              <button className="btn ghost" disabled={interactionBusy === req.request_id}
                onClick={() => void answerInteraction(req, '', null, true)}>取消</button>
            </div>
          </div>
        ))}
        {view === 'trace' ? (
          /* B1：轨迹视图——按轮 / 块 / 记录三层展开 run_events */
          <TraceView sid={sid} highlightCall={highlightCall} busy={busy} />
        ) : (
        <div className="chat-scroll" ref={chatScrollRef} onScroll={onChatScroll}>
          {loadingSession ? (
            /* 切换会话/任务时先出骨架，避免闪一下空欢迎页 */
            <div className="chat-skeleton" aria-busy="true" aria-label="正在加载会话">
              <div className="sk-row">
                <span className="sk-avatar" />
                <div className="sk-lines">
                  <div className="sk-line w40" /><div className="sk-line w85" /><div className="sk-line w60" />
                </div>
              </div>
              <div className="sk-row user"><div className="sk-bubble" /></div>
              <div className="sk-row">
                <span className="sk-avatar" />
                <div className="sk-lines"><div className="sk-line w60" /><div className="sk-line w85" /></div>
              </div>
            </div>
          ) : messages.length === 0 ? (
            <div className="welcome">
              <img src={LOGO} alt="" className="welcome-logo" />
              <h1>本地小模型，也能好好干活</h1>
              <p>粘贴文字、拖入 Word / PPT / Excel / PDF，或让我读取工作区代码。<br />
                <span>推理默认关闭，文档离线解析后按需检索，不撑爆上下文。</span></p>
              <div className="examples">
                {EXAMPLES.map((ex) => (
                  <button key={ex.title} className="example" title={`填入输入框：${ex.text}`}
                    onClick={() => fillExample(ex)}>
                    <span className="example-icon"><Icon name={ex.icon} size={18} /></span>
                    <span>
                      <strong>{ex.title}{ex.needTask && <em className="example-need">需要工作目录</em>}</strong>
                      <small>{ex.text}</small>
                    </span>
                    <Icon name="chevron" size={14} />
                  </button>
                ))}
              </div>
              <p className="example-note">点示例只会填进输入框，可继续改；带「需要工作目录」的示例会在当前任务的工作区里读写文件。</p>
            </div>
          ) : (
            <div className="messages">
              {messages.map((m) => (
                <div key={m.id} className={`msg ${m.role} ${m.error ? 'error' : ''}`}>
                  {m.role === 'user'
                    ? (persona?.avatar
                        ? <span className="msg-avatar user">
                            {persona.avatar.startsWith('data:image/')
                              ? <img src={persona.avatar} alt="" />
                              : <span className="avatar-emoji">{persona.avatar}</span>}
                          </span>
                        : <span className="msg-avatar user"><Icon name="user" size={16} /></span>)
                    : <img src={LOGO} alt="" className="msg-avatar" />}
                  <div className="msg-main">
                    <div className="msg-head">
                      <span className="role-name">{m.role === 'user' ? '你' : m.role === 'assistant' ? '助手' : m.role}</span>
                      {m.streaming && <span className="typing">生成中…</span>}
                      {!m.streaming && m.stopped && <span className="msg-stopped">已停止生成</span>}
                      {m.role === 'assistant' && !m.streaming && m.content && (
                        <button className="msg-copy" title="复制回答" onClick={() => void copyMessage(m)}>
                          <Icon name={m.copied ? 'check' : 'copy'} size={13} /> {m.copied ? '已复制' : '复制'}
                        </button>
                      )}
                    </div>
                    {!!m.attachments?.length && (
                      <div className="msg-att">
                        {m.attachments.map((a) => (
                          <span key={a.doc_id} className="att-chip"><Icon name="file" size={13} />{a.name}</span>
                        ))}
                      </div>
                    )}
                    {/* B3：用户消息中的 @ 引用 */}
                    {!!m.mentions?.length && (
                      <div className="msg-att">
                        {m.mentions.map((mv, i) => (
                          <span key={i} className="att-chip mention-chip" title={mv}>
                            <Icon name="layers" size={13} /><b>{mv.split(/[\\/]/).pop() || mv.slice(0, 24)}</b>
                          </span>
                        ))}
                      </div>
                    )}
                    {m.thinking && (
                      <details className="thinking">
                        <summary><Icon name="bolt" size={13} /> 推理过程（不入会话历史）</summary>
                        <div>{m.thinking}</div>
                      </details>
                    )}
                    {!!m.steps?.length && (
                      <div className="step-cards">
                        <div className="step-cards-title">文档分步处理 · 共 {m.steps[0]?.total || m.steps.length} 步</div>
                        {m.steps.map((s) => (
                          <details key={s.index} className={`step-card ${s.status}`} open={s.status === 'running'}>
                            <summary>
                              <b>第 {s.index}/{s.total} 步</b>
                              <span className="step-state">{s.status === 'done' ? '已完成' : '处理中…'}</span>
                              {s.preview && <small>{s.preview}</small>}
                            </summary>
                            {s.summary && <div className="step-summary">{s.summary}</div>}
                          </details>
                        ))}
                      </div>
                    )}
                    {/* 工具执行过程在上，最终结论在下（对齐主流 agent 阅读顺序）；连续调用折叠为一组单行摘要 */}
                    {!!m.tools?.length && (
                      <div className="tool-cards">
                        {m.tools.length > 1 ? (
                          <ToolGroup tools={m.tools}
                            onDecide={(rid, d) => void decide(rid, d)} onToggle={toggleTool}
                            onTrace={(cid) => { setHighlightCall(cid); setView('trace') }} />
                        ) : (
                          <ExecCard t={m.tools[0]} onDecide={(rid, d) => void decide(rid, d)} onToggle={toggleTool}
                            onTrace={(cid) => { setHighlightCall(cid); setView('trace') }} />
                        )}
                      </div>
                    )}
                    <div className={`bubble ${m.role === 'assistant' ? 'rich' : ''}`}>
                      {m.role === 'assistant'
                        ? <><Markdown content={m.content} />{m.streaming && <span className="cursor" />}</>
                        : <>{m.content}{m.streaming && <span className="cursor" />}</>}
                    </div>
                    {/* F-44 任务完成复核卡 */}
                    {m.role === 'assistant' && !m.streaming && m.review && m.review.met !== null && (
                      <div className={`review-card ${m.review.met ? 'ok' : 'warn'}`}>
                        <div className="review-head">
                          <span className="review-badge">{m.review.met ? '✓ 复核通过' : '⚠ 未完全满足'}</span>
                          {m.review.summary && <span className="review-summary">{m.review.summary}</span>}
                        </div>
                        {(m.review.gaps || []).length > 0 && (
                          <ul className="review-gaps">
                            {(m.review.gaps || []).map((g, i) => <li key={i}>{g}</li>)}
                          </ul>
                        )}
                      </div>
                    )}
                    {/* 生成成果物：write/edit 成功的文件提供一键打开 / 定位目录 */}
                    {m.role === 'assistant' && !m.streaming && (() => {
                      const arts = (m.tools || []).filter((t) =>
                        (t.name === 'write' || t.name === 'edit') && t.ok
                        && !!(t.args as Record<string, unknown> | undefined)?.path)
                      if (!arts.length) return null
                      return (
                        <div className="artifacts">
                          <span className="artifacts-label"><Icon name="folder" size={12} /> 成果物</span>
                          {arts.map((t, i) => {
                            const p = String((t.args as Record<string, unknown>).path)
                            const fname = p.split(/[\\/]/).pop() || p
                            return (
                              <span key={i} className="artifact-chip" title={p}>
                                <Icon name="file" size={12} /> <b>{fname}</b>
                                {/* F-52：点击产物卡在右栏预览定位 */}
                                <button onClick={() => { setPanelOpen(true); setPanelTab('preview'); setPanelPreviewPath(p) }}>预览</button>
                                <button onClick={() => void openPath(p)}>打开</button>
                                <button onClick={() => void openPath(p, true)}>目录</button>
                              </span>
                            )
                          })}
                        </div>
                      )
                    })()}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
        )}

        <div className="composer-wrap">
          {/* A3 守卫条：模型未连接或无任务时给出明确下一步 */}
          {!engineDead && guardHint && (
            <div className="composer-guard" role="alert">
              <span>⚠ {guardHint.text}</span>
              <button onClick={() => {
                if (guardHint.action === 'model') openSettings('model')
                else setTaskModal({ title: '', goal: '', workspace: '', workspace_mode: 'create', requirement: '' })
              }}>立即处理</button>
            </div>
          )}
          {!!attachments.length && (
            <div className="composer-att">
              {attachments.map((a) => (
                <span key={a.doc_id} className="att-chip attached">
                  <Icon name="file" size={13} /> {a.name} <small>约 {a.tokens} token</small>
                  <button title="移除附件" onClick={() => setAttachments((prev) => prev.filter((x) => x.doc_id !== a.doc_id))}>
                    <Icon name="close" size={12} />
                  </button>
                </span>
              ))}
            </div>
          )}
          {!!images.length && (
            <div className="composer-att">
              {images.map((src, i) => (
                <span key={i} className="att-chip image-chip">
                  <img src={src} alt={`图片 ${i + 1}`} />
                  <button title="移除图片" onClick={() => setImages((prev) => prev.filter((_, j) => j !== i))}>
                    <Icon name="close" size={12} />
                  </button>
                </span>
              ))}
              <small>图片将随消息送入多模态模型（纯文本模型会给出提示）</small>
            </div>
          )}
          {/* B3：@ 引用 chips */}
          {!!mentions.length && (
            <div className="composer-att">
              {mentions.map((mval) => (
                <span key={mval} className="att-chip mention-chip" title={mval}>
                  <Icon name="layers" size={13} /> <b>{mval.split(/[\\/]/).pop() || mval.slice(0, 24)}</b>
                  <button title="移除引用" onClick={() => setMentions((prev) => prev.filter((x) => x !== mval))}>
                    <Icon name="close" size={12} />
                  </button>
                </span>
              ))}
              <small>引用内容将注入本轮上下文，agent 可直接读取</small>
            </div>
          )}
          {/* F-14b：/ 或 @ 唤醒的技能 chips */}
          {!!wakeSkills.length && (
            <div className="composer-att">
              {wakeSkills.map((sid) => (
                <span key={sid} className="att-chip mention-chip" title={sid}>
                  <Icon name="chat" size={13} /> <b>技能 · {skillOptions.find((s) => s.id === sid)?.name || sid}</b>
                  <button title="移除唤醒" onClick={() => setWakeSkills((prev) => prev.filter((x) => x !== sid))}>
                    <Icon name="close" size={12} />
                  </button>
                </span>
              ))}
              <small>已唤醒技能：发送后技能全文将强制注入本轮对话</small>
            </div>
          )}
          {/* 关键操作失败就地提示（上传 / 解析 / 文件类型） */}
          {composerError && (
            <div className="composer-error" role="alert">
              <Icon name="info" size={12} />
              <span>{composerError}</span>
              <button title="关闭提示" onClick={() => setComposerError('')}>✕</button>
            </div>
          )}
          {/* B3：斜杠命令 / @ 引用 弹出菜单 */}
          {cmdMenu && (
            <div className="cmd-menu">
              {cmdMenu.kind === 'slash' ? (
                <>
                  <div className="cmd-menu-title">命令（↑↓ 选择 · Enter 执行 · Esc 关闭）</div>
                  {slashFiltered.map((c, i) => (
                    <button key={c.cmd} className={`cmd-item ${i === cmdMenu.index ? 'on' : ''}`}
                      onMouseEnter={() => setCmdMenu({ ...cmdMenu, index: i })}
                      onClick={() => void runSlashCommand(c.value)}>
                      <code>{c.cmd}</code>
                      <span><b>{c.label}</b><small>{c.hint}</small></span>
                    </button>
                  ))}
                  {!slashFiltered.length && <div className="cmd-empty">没有匹配的命令</div>}
                </>
              ) : (
                <>
                  <div className="cmd-menu-title">引用文件或任务记忆（↑↓ 选择 · Enter 确认 · Esc 关闭）</div>
                  {atFiltered.map((it, i) => (
                    <button key={`${it.value}-${i}`} className={`cmd-item ${i === cmdMenu.index ? 'on' : ''}`}
                      onMouseEnter={() => setCmdMenu({ ...cmdMenu, index: i })}
                      onClick={() => pickMention(it)}>
                      <Icon name={it.sub.includes('记忆') ? 'layers' : 'file'} size={14} />
                      <span><b>{it.label}</b><small>{it.value.length > 60 ? it.value.slice(0, 60) + '…' : it.value} · {it.sub}</small></span>
                    </button>
                  ))}
                  {!atFiltered.length && <div className="cmd-empty">没有匹配的文件或记忆（输入更多字符过滤）</div>}
                </>
              )}
            </div>
          )}
          <div className="composer">
            <textarea ref={taRef} value={input} onChange={(e) => onInputChange(e.target.value)}
              onKeyDown={onKeyDown} onPaste={onPaste} rows={1} disabled={!canChat}
              placeholder={attachments.length
                ? `针对已加载的附件提问…（${sendHint}）`
                : `粘贴内容或输入消息…（可直接拖入文件，${sendHint}）`} />
            <div className="composer-bar">
              <div className="composer-left">
                <button className="tool-btn" title="上传附件（也可粘贴 / 拖拽文件）" onClick={() => fileRef.current?.click()}>
                  <Icon name="paperclip" size={17} />
                </button>
                {/* 本任务文档：跨会话复用已解析文档，或清理不再需要的文档 */}
                <span className="doc-wrap">
                  <button className={`tool-btn ${docPickerOpen ? 'on' : ''}`}
                    title="本任务文档：查看 / 加入附件 / 删除"
                    onClick={toggleDocPicker}>
                    <Icon name="layers" size={17} />
                  </button>
                  {docPickerOpen && (
                    <>
                      <div className="menu-mask" onClick={() => setDocPickerOpen(false)} />
                      <div className="doc-menu" role="dialog" aria-label="本任务文档">
                        <div className="pm-title doc-menu-head">
                          <span>本任务文档 · 共 {docPickerDocs.length} 份</span>
                          <button className="doc-menu-refresh" disabled={docPickerLoading}
                            onClick={() => void loadTaskDocs()}>{docPickerLoading ? '加载中…' : '刷新'}</button>
                        </div>
                        <div className="doc-menu-list">
                          {docPickerDocs.map((d) => {
                            const added = attachments.some((a) => a.doc_id === d.doc_id)
                            return (
                              <div key={d.doc_id} className="doc-menu-row">
                                <span className={`file-badge ${d.type || 'txt'}`}>{(d.type || 'txt').slice(0, 3).toUpperCase()}</span>
                                <span className="doc-menu-name">
                                  <b title={d.name}>{d.name}</b>
                                  <small>{d.blocks ?? 0} 块 · 约 {d.total_tokens ?? d.tokens ?? 0} token</small>
                                </span>
                                <button className="doc-menu-act" disabled={added}
                                  onClick={() => attachDoc(d)}>{added ? '已加入' : '加入附件'}</button>
                                <button className="doc-menu-del" title="删除文档（含解析结果）"
                                  onClick={() => void removeDocFile(d)}>删除</button>
                              </div>
                            )
                          })}
                          {!docPickerDocs.length && !docPickerLoading && (
                            <div className="doc-menu-empty">
                              当前任务还没有文档<br />
                              <span>点回形针上传或在输入框拖入文件，会自动归入本任务</span>
                            </div>
                          )}
                        </div>
                        <div className="doc-menu-foot">加入附件后可针对文档提问；删除会同时移除库记录与解析文件</div>
                      </div>
                    </>
                  )}
                </span>
                <button className="tool-btn" title="添加图片（送入多模态视觉通道，最多 4 张）"
                  onClick={() => imageRef.current?.click()}><Icon name="file" size={17} /></button>
                {/* A1：任务工作路径常驻指示（agent 的读写与执行目录） */}
                <span className="ws-chip" title={currentTask?.workspace
                  ? `任务工作路径：${currentTask.workspace}`
                  : '当前任务未设置工作路径（使用全局默认工作区，可在任务详情中修改）'}>
                  <Icon name="folder" size={13} />
                  <b>{currentTask?.workspace
                    ? (currentTask.workspace.split(/[\\/]/).filter(Boolean).pop() || currentTask.workspace)
                    : '默认工作区'}</b>
                </span>
                {/* A1：权限档位常驻指示，点击快捷切换 */}
                {env && (
                  <span className="perm-wrap">
                    <button className={`perm-chip ${PRESETS[env.permission_preset]?.cls || ''}`}
                      title={`当前权限：${PRESETS[env.permission_preset]?.label || env.permission_preset}\n${PRESETS[env.permission_preset]?.desc || ''}\n点击切换档位`}
                      onClick={() => setPermMenuOpen((v) => !v)}>
                      <Icon name="shield" size={13} /> {PRESETS[env.permission_preset]?.label || env.permission_preset}
                      <Icon name="chevron" size={11} />
                    </button>
                    {permMenuOpen && (
                      <>
                        <div className="menu-mask" onClick={() => setPermMenuOpen(false)} />
                        <div className="perm-menu">
                          <div className="pm-title">权限档位</div>
                          {Object.entries(PRESETS).map(([key, p]) => (
                            <button key={key} className={`perm-item ${key === env.permission_preset ? 'on' : ''} ${p.cls}`}
                              onClick={() => void changePreset(key)}>
                              <b>{p.label}{key === env.permission_preset && <em> · 当前</em>}</b>
                              <small>{p.desc}</small>
                            </button>
                          ))}
                          <button className="perm-more" onClick={() => { setPermMenuOpen(false); openSettings('permission') }}>
                            审批策略与沙箱设置…
                          </button>
                        </div>
                      </>
                    )}
                  </span>
                )}
                <span className="composer-tip">
                  {uploading
                    ? '正在解析…'
                    : `${attachments.length ? `${attachments.length} 个附件 · ` : '支持粘贴文本、截图或拖入文档 · '}${sendKey} 发送`}
                </span>
              </div>
              {busy ? (
                <button className="send stop" onClick={stopGeneration}><Icon name="stop" size={15} /> 停止</button>
              ) : (
                <button className="send" onClick={() => void send()} disabled={!input.trim()}><Icon name="send" size={15} /> 发送</button>
              )}
            </div>
          </div>
          <input ref={fileRef} type="file" hidden multiple
            accept=".pdf,.doc,.docx,.ppt,.pptx,.xls,.xlsx,.xlsm,.txt,.md,.png,.jpg,.jpeg,.webp"
            onChange={(e) => { if (e.target.files) handleFiles(e.target.files); e.target.value = '' }} />
          <input ref={imageRef} type="file" hidden multiple accept="image/*"
            onChange={(e) => { onPickImages(e.target.files); e.target.value = '' }} />
          {/* B5：上下文与遥测合并为一处（轮数 / Token / 占比 / 模型画像），点击展开精算明细 */}
          {ui.show_budget && (
            <>
              <button className={`telemetry ${teleOpen ? 'open' : ''}`} onClick={() => setTeleOpen((v) => !v)}
                title="点击展开 / 收起上下文精算明细">
                <span className="tele-mono">{telemetryText}</span>
                <Icon name="chevron" size={12} />
              </button>
              {teleOpen && (
                <div className="tele-detail" onClick={() => setTeleOpen(false)}>
                  <div className="tele-line">{budgetTitle}</div>
                  {budget?.breakdown && budget.breakdown.mode !== 'large' && (
                    <div className="tele-grid">
                      <span>可用输入 <b>{budget.breakdown.available_input}</b></span>
                      <span>输出预留 <b>−{budget.breakdown.output_reserve}</b></span>
                      <span>工具 schema <b>−{budget.breakdown.tool_schema_tokens}</b></span>
                      <span>余量 <b>{budget.breakdown.headroom}</b></span>
                      <span>校准 <b>×{budget.calibration?.factor ?? 1}</b></span>
                      <span>模型 <b>{profile?.provider || '—'} · {mode === 'large' ? '原生上下文' : '精算'}</b></span>
                    </div>
                  )}
                </div>
              )}
            </>
          )}
        </div>
      </main>

      {/* B2：右侧产物面板（文件 / 预览 / 改动 / 终端），写文件自动展开「改动」 */}
      {panelOpen && (
        <SidePanel
          taskId={taskId}
          tab={panelTab}
          onTab={(t) => setPanelTab(t)}
          onClose={() => { panelDismissedRef.current = true; setPanelOpen(false) }}
          onWidth={(w) => {
            // 拖拽结束后持久化面板宽度：只更新本地 ui，避免整轮 refresh 打断输入
            setUi((prev) => ({ ...prev, panel_width: w }))
            void api.setPreferences({ ui: { panel_width: w } }).catch(() => {})
          }}
          diffs={diffs}
          terminal={terminal}
          previewPath={panelPreviewPath}
          onPreview={(p) => { setPanelPreviewPath(p); setPanelTab('preview') }}
        />
      )}

      {dropActive && <div className="drop-overlay"><div><Icon name="paperclip" size={28} /><strong>松开以添加附件</strong><span>Word · PPT · Excel · PDF · 图片 · 文本</span></div></div>}

      {engineDead && (
        <div className="conn-banner" role="alert">
          <span className="conn-banner-text">
            ⚠️ 引擎未连接（127.0.0.1:8765）——对话与设置暂不可用，正在自动重试。{status && <em> {status}</em>}
          </span>
          <span className="conn-banner-actions">
            <button onClick={() => void refresh()}>重试</button>
            <button onClick={() => void restartShellEngine()}>重启引擎</button>
          </span>
        </div>
      )}

      {advancedOpen && (
        <AdvancedPanel
          taskId={taskId}
          sid={sid}
          onClose={() => setAdvancedOpen(false)}
          onNotice={(m) => setStatus(m)}
          onSessionCreated={(id) => {
            void refresh()
            applySid(id)
            writeSessionMessages(id, () => [])
          }}
        />
      )}

      {settingsOpen && (config ? (
        <SettingsCenter
          config={config}
          initialTab={settingsTab}
          onClose={closeSettings}
          onPreview={setUi}
          onSaved={onSettingsSaved}
          taskId={taskId}
          showModel={settingsShowModel}
          onInvokeSession={(sid2) => void invokeSkillSession(sid2)}
        />
      ) : (
        <div className="modal-mask" onMouseDown={(e) => { if (e.target === e.currentTarget) setSettingsOpen(false) }}>
          <div className="modal" role="dialog" aria-label="设置">
            <div className="modal-head">
              <div><h2>设置中心</h2><p>当前无法连接本机引擎，设置不可用</p></div>
              <button className="icon-btn" title="关闭" onClick={closeSettings}>✕</button>
            </div>
            <div className="field wide" style={{ padding: 16 }}>
              <p>状态：{status}</p>
              <p style={{ marginTop: 8 }}>
                引擎应运行在 <code>http://127.0.0.1:8765</code>。应用会每 4 秒自动重试；也可以立即操作：
              </p>
              <div style={{ marginTop: 12, display: 'flex', gap: 8 }}>
                <button onClick={() => void refresh()}>重试连接</button>
                <button onClick={() => void restartShellEngine()}>重启引擎</button>
              </div>
            </div>
          </div>
        </div>
      ))}

      {taskModal && (
        <div className="modal-mask" onMouseDown={(e) => { if (e.target === e.currentTarget) setTaskModal(null) }}>
          <div className="modal task-modal" role="dialog" aria-label="任务">
            <div className="modal-head">
              <div><h2>{taskModal.id ? '编辑任务' : '新建任务'}</h2>
                <p>任务是工作单元，可切换、带目标与状态；每个任务下有多个会话</p></div>
              <button className="icon-btn" title="关闭" onClick={() => setTaskModal(null)}>✕</button>
            </div>
            <div className="task-modal-body">
              <label className="field wide"><span>任务名称</span>
                <input autoFocus value={taskModal.title}
                  onChange={(e) => setTaskModal({ ...taskModal, title: e.target.value })}
                  onKeyDown={(e) => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) void saveTask() }}
                  placeholder="例如：Q3 数据落标 / 复盘 A 项目调用链" />
              </label>
              <div className="field wide"><span>任务工作目录</span>
                <div className="chip-row">
                  {([
                    ['create', '新建独立文件夹'], ['existing', '选择已有文件夹'], ['inherit', '使用全局工作区'],
                  ] as const).map(([mode, label]) => (
                    <button key={mode} className={`chip-btn ${taskModal.workspace_mode === mode ? 'on' : ''}`}
                      onClick={() => setTaskModal({ ...taskModal, workspace_mode: mode, workspace: '' })}>{label}</button>
                  ))}
                </div>
                {taskModal.workspace_mode === 'existing' && (
                  <div className="workspace-picker">
                    <input value={taskModal.workspace}
                      onChange={(e) => setTaskModal({ ...taskModal, workspace: e.target.value })}
                      placeholder="如 D:\code\myproject" />
                    <button className="btn ghost" onClick={async () => {
                      try {
                        const path = await chooseFolder(taskModal.workspace)
                        if (path) setTaskModal({ ...taskModal, workspace: path })
                      } catch (e) { setStatus(`选择文件夹失败：${(e as Error).message}`) }
                    }}>浏览…</button>
                  </div>
                )}
                <small>{taskModal.workspace_mode === 'create'
                  ? '保存任务时自动创建 data/workspace/tasks/<任务ID>-<任务名称>，不会提前产生空目录。'
                  : taskModal.workspace_mode === 'inherit'
                    ? '不单独指定目录，沿用扩展中心中的全局工作区。'
                    : '文件读写与命令将在此目录下执行；浏览器环境可手动输入绝对路径。'}</small>
              </div>
              <label className="field wide"><span>任务目标（可选，稍后可改）</span>
                <textarea rows={2} value={taskModal.goal}
                  onChange={(e) => setTaskModal({ ...taskModal, goal: e.target.value })}
                  placeholder="这个任务要达成什么？会作为该任务对话的背景目标" />
              </label>
              <label className="field wide"><span>需求描述（可选，填写后自动生成任务规划）</span>
                <textarea rows={3} value={taskModal.requirement}
                  onChange={(e) => setTaskModal({ ...taskModal, requirement: e.target.value })}
                  placeholder="详细需求：做什么、约束是什么、验收标准……生成目标 / 决策点 / 步骤 / 验收的规划" />
              </label>
              {taskModal.error && (
                <div className="field-error" role="alert">
                  <Icon name="info" size={12} /> {taskModal.error}
                </div>
              )}
            </div>
            <div className="panel-foot">
              <span className="foot-spacer" />
              <button className="btn ghost" onClick={() => setTaskModal(null)}>取消</button>
              <button className="btn primary" onClick={() => void saveTask()}>
                {taskModal.id ? '保存修改' : '创建任务'}
              </button>
            </div>
          </div>
        </div>
      )}
      {taskDetail && (
        <div className="modal-mask" onMouseDown={(e) => { if (e.target === e.currentTarget) setTaskDetail(null) }}>
          <div className="modal task-detail-modal" role="dialog" aria-label="任务详情">
            <div className="modal-head">
              <div><h2>任务详情 · {taskDetail.title}</h2>
                <p>需求驱动的规划与跨会话记忆（R2 / R3）</p></div>
              <button className="icon-btn" title="关闭" onClick={() => setTaskDetail(null)}>✕</button>
            </div>
            <div className="task-detail-body">
              <div className="detail-section">
                <div className="detail-head"><span>基本信息</span></div>
                <div className="detail-kv">
                  <label>工作路径</label>
                  <code>{taskDetail.workspace || '未设置（使用全局工作区）'}</code>
                </div>
                <div className="detail-kv"><label>目标</label><span>{taskDetail.goal || '—'}</span></div>
                <div className="detail-kv"><label>需求描述</label>
                  <span>{taskDetail.meta?.requirement || '—（编辑任务可填写，填写后自动生成规划）'}</span></div>
              </div>
              <div className="detail-section">
                <div className="detail-head">
                  <span>任务规划 {taskDetail.meta?.plan_updated_at && <em>{taskDetail.meta.plan_updated_at}</em>}</span>
                  <button className="btn ghost sm" disabled={planGenerating} onClick={() => void regeneratePlan()}>
                    {planGenerating ? '生成中…' : taskDetail.meta?.plan ? '重新生成' : '生成规划'}
                  </button>
                </div>
                {taskDetail.meta?.plan_error && (
                  <div className="plan-error">规划生成失败：{taskDetail.meta.plan_error}</div>
                )}
                {taskDetail.meta?.plan ? (
                  <div className="plan-view">
                    {taskDetail.meta.plan.goal && <p className="plan-goal"><b>目标：</b>{taskDetail.meta.plan.goal}</p>}
                    {!!taskDetail.meta.plan.decisions?.length && (
                      <div><b>决策点</b><ul>{taskDetail.meta.plan.decisions.map((d, i) => <li key={i}>{d}</li>)}</ul></div>
                    )}
                    {!!taskDetail.meta.plan.steps?.length && (
                      <div><b>步骤</b><ol>{taskDetail.meta.plan.steps.map((s, i) =>
                        <li key={i}><strong>{s.title}</strong>{s.detail && <small>{s.detail}</small>}</li>)}</ol></div>
                    )}
                    {!!taskDetail.meta.plan.acceptance?.length && (
                      <div><b>验收标准</b><ul>{taskDetail.meta.plan.acceptance.map((a, i) => <li key={i}>{a}</li>)}</ul></div>
                    )}
                    {!!taskDetail.meta.plan.risks?.length && (
                      <div><b>风险与对策</b><ul>{taskDetail.meta.plan.risks.map((r, i) => <li key={i}>{r}</li>)}</ul></div>
                    )}
                  </div>
                ) : (
                  <div className="plan-empty">
                    {planGenerating ? '正在根据需求生成规划…' : '还没有规划。填写需求描述后点「生成规划」'}
                  </div>
                )}
              </div>
              <div className="detail-section">
                <div className="detail-head">
                  <span>任务记忆
                    <em>{taskMemories.length}</em>
                    <small>自动 {taskMemories.filter((m) => m.source === 'auto').length} · 手动 {taskMemories.filter((m) => m.source === 'manual').length}，跨会话沉淀，每轮对话自动提炼</small>
                  </span>
                </div>
                <div className="mem-add">
                  <input value={memInput}
                    onChange={(e) => setMemInput(e.target.value)}
                    onKeyDown={(e) => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) void addMemory() }}
                    placeholder="手动补充一条任务记忆，如：输出用 7 列精简格式" />
                  <button className="btn ghost sm" disabled={!memInput.trim()} onClick={() => void addMemory()}>添加</button>
                </div>
                <div className="mem-filter">
                  <Icon name="search" size={13} />
                  <input value={memFilter} onChange={(e) => setMemFilter(e.target.value)}
                    placeholder="过滤记忆（支持内容关键词与 auto / manual 来源筛选）" />
                </div>
                <div className="mem-list">
                  {(() => {
                    const kw = memFilter.trim().toLowerCase()
                    const shown = taskMemories.filter((m) => !kw
                      || m.content.toLowerCase().includes(kw)
                      || m.source.includes(kw) || (kw === '自动' && m.source === 'auto') || (kw === '手动' && m.source === 'manual'))
                    if (!taskMemories.length) return <div className="plan-empty">暂无记忆。对话几轮后这里会自动沉淀关键信息。</div>
                    if (!shown.length) return <div className="plan-empty">没有匹配「{memFilter}」的记忆</div>
                    return shown.map((m) => (
                      <div key={m.id} className="mem-row">
                        <span className={`mem-src ${m.source}`}>{m.source === 'auto' ? '自动' : '手动'}</span>
                        <span className="mem-content">{m.content}</span>
                        <button className="task-mini danger" title="删除" onClick={() => void removeMemory(m.id)}>✕</button>
                      </div>
                    ))
                  })()}
                </div>
              </div>
            </div>
          </div>
        </div>
      )}
      {askConfirm && (
        <div className="modal-mask" onMouseDown={(e) => { if (e.target === e.currentTarget) settleConfirm(false) }}>
          <div className="modal confirm-modal" role="alertdialog" aria-modal="true" aria-label={askConfirm.title}>
            <div className="modal-head">
              <div>
                <h2>{askConfirm.title}</h2>
                {askConfirm.desc && <p>{askConfirm.desc}</p>}
              </div>
              <button className="icon-btn" title="关闭（Esc）" onClick={() => settleConfirm(false)}>✕</button>
            </div>
            <div className="panel-foot">
              <span className="foot-spacer" />
              <button className="btn ghost" onClick={() => settleConfirm(false)}>取消</button>
              <button className={`btn ${askConfirm.danger ? 'danger' : 'primary'}`} autoFocus
                onClick={() => settleConfirm(true)}>{askConfirm.okText || '确定'}</button>
            </div>
          </div>
        </div>
      )}
      {toast && <div className="toast" role="status" aria-live="polite">{toast}</div>}
    </div>
  )
}
