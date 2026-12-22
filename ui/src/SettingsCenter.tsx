import { useCallback, useEffect, useState } from 'react'
import { api, getAppVersion, getEngineShellStatus } from './api'
import AppearanceSettings from './AppearanceSettings'
import ExtensionSettings from './ExtensionSettings'
import ModelSettings from './ModelSettings'
import PermissionSettings from './PermissionSettings'
import PersonaSettings from './PersonaSettings'
import WorkflowSettings from './WorkflowSettings'
import type { ConfigResponse, PreferencesResponse, UIPreferences } from './types'

export type SettingsTab = 'model' | 'appearance' | 'persona' | 'workflows' | 'extension' | 'permission'

interface Props {
  config: ConfigResponse
  initialTab: SettingsTab
  onClose: () => void
  onPreview: (ui: UIPreferences) => void
  onSaved: (note: string) => void
  taskId: string
  /** 是否展示「模型设置」页签：模型运行入口为 true；设置入口为 false（模型走侧栏「模型运行」） */
  showModel?: boolean
  onInvokeSession?: (sessionId: string) => void
}

const TABS: Array<{ key: SettingsTab; label: string; desc: string; icon: React.ReactNode }> = [
  {
    key: 'model', label: '模型设置', desc: '端点 / 切换 / 推理',
    icon: <><rect x="7" y="7" width="10" height="10" rx="2" /><path d="M9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3" /></>,
  },
  {
    key: 'appearance', label: '样式设置', desc: '主题 / 字号 / 布局',
    icon: <><circle cx="12" cy="12" r="9" /><path d="M12 3a9 9 0 0 0 0 18z" /></>,
  },
  {
    key: 'persona', label: '个人画像', desc: '习惯 / 标签 / 备注',
    icon: <><circle cx="12" cy="8" r="3.5" /><path d="M5 20a7 7 0 0 1 14 0" /></>,
  },
  {
    key: 'workflows', label: '工作流', desc: '模板 / 启用 / 编排',
    icon: <><rect x="4" y="4" width="6" height="6" rx="1" /><rect x="14" y="14" width="6" height="6" rx="1" /><path d="M10 7h4a3 3 0 0 1 3 3v4" /><path d="M7 10v4a3 3 0 0 0 3 3h1" /></>,
  },
  {
    key: 'extension', label: '扩展中心', desc: '工作区 / 技能 / MCP',
    icon: <><path d="M12 2v4m0 12v4M2 12h4m12 0h4M4.9 4.9l2.8 2.8m8.6 8.6 2.8 2.8m0-14.2-2.8 2.8m-8.6 8.6-2.8 2.8" /><rect x="9" y="9" width="6" height="6" rx="1" /></>,
  },
  {
    key: 'permission', label: '权限与沙箱', desc: '档位 / 审批 / 实测',
    icon: <path d="M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z" />,
  },
]

const TAB_KEY = 'sparrowwork.settings.tab'

/** 上次停留的设置页签（只记在本机，用于重新打开设置时回到同一页） */
export function readLastSettingsTab(showModel: boolean): SettingsTab | null {
  try {
    const t = localStorage.getItem(TAB_KEY) as SettingsTab | null
    if (!t || !TABS.some((x) => x.key === t)) return null
    return !showModel && t === 'model' ? null : t
  } catch { return null }
}

export default function SettingsCenter({ config, initialTab, onClose, onPreview, onSaved,
                                          taskId,
                                          showModel = true, onInvokeSession }: Props) {
  const [tab, setTab] = useState<SettingsTab>(initialTab)
  const [data, setData] = useState<PreferencesResponse | null>(null)
  const [error, setError] = useState('')
  const [shellVersion, setShellVersion] = useState('')
  const [enginePath, setEnginePath] = useState('')

  // 切页签时记住位置，下次打开直接回到这里
  const pickTab = (t: SettingsTab) => {
    setTab(t)
    try { localStorage.setItem(TAB_KEY, t) } catch { /* 隐私模式写入失败忽略 */ }
  }

  const visibleTabs = showModel ? TABS : TABS.filter((t) => t.key !== 'model')
  // 若从无模型页签的入口打开而 initialTab 恰好是 model，则回落到样式设置
  useEffect(() => {
    if (!showModel && initialTab === 'model') setTab('appearance')
    else setTab(initialTab)
  }, [initialTab, showModel])

  useEffect(() => {
    void getAppVersion().then((v) => { if (v) setShellVersion(v) })
    void getEngineShellStatus().then((s) => { if (s?.engine_path) setEnginePath(s.engine_path) })
  }, [])

  const load = useCallback(async () => {
    try {
      setData(await api.preferences())
      setError('')
    } catch (e) {
      setError(`加载设置失败：${(e as Error).message}`)
    }
  }, [])

  useEffect(() => { void load() }, [load])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  return (
    <div className="modal-mask" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose() }}>
      <div className="modal settings-modal" role="dialog" aria-label="设置">
        <div className="modal-head">
          <div>
            <h2>设置</h2>
            <p>模型、样式与画像都保存在本机，不会上传</p>
          </div>
          <button className="icon-btn" title="关闭（Esc）" onClick={onClose}>✕</button>
        </div>

        <div className="settings-layout">
          <nav className="settings-nav">
            {visibleTabs.map((t) => (
              <button key={t.key} className={tab === t.key ? 'on' : ''} onClick={() => pickTab(t.key)}>
                <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor"
                  strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{t.icon}</svg>
                <span><b>{t.label}</b><small>{t.desc}</small></span>
              </button>
            ))}
            <div className="settings-nav-foot">
              <b>关于</b><br />
              壳版本 v{shellVersion || '？'}<br />
              引擎版本 v{config?.engine_version || '？'}<br />
              {enginePath && <small title={enginePath}>引擎：{enginePath.length > 34 ? enginePath.slice(-34) : enginePath}</small>}
            </div>
          </nav>

          <div className="settings-content">
            {error && <div className="mock-warn">{error}</div>}
            {tab === 'model' && <ModelSettings config={config} onSaved={onSaved} />}
            {tab === 'appearance' && data && (
              <AppearanceSettings ui={data.ui} onPreview={onPreview}
                onSaved={(ui, note) => { onPreview(ui); onSaved(note); void load() }} />
            )}
            {tab === 'persona' && data && (
              <PersonaSettings data={data} onRefresh={() => void load()} onSaved={onSaved} />
            )}
            {tab === 'extension' && <ExtensionSettings onSaved={onSaved} taskId={taskId} onInvokeSession={onInvokeSession} />}
            {tab === 'workflows' && <WorkflowSettings onSaved={onSaved} />}
            {tab === 'permission' && <PermissionSettings onSaved={onSaved} />}
            {!data && tab !== 'model' && tab !== 'extension' && tab !== 'permission' && tab !== 'workflows' && !error && <div className="list-empty">加载中…</div>}
          </div>
        </div>
      </div>
    </div>
  )
}
