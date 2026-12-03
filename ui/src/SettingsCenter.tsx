import { useCallback, useEffect, useState } from 'react'
import { api, getAppVersion, getEngineShellStatus } from './api'
import AppearanceSettings from './AppearanceSettings'
import ExtensionSettings from './ExtensionSettings'
import ModelSettings from './ModelSettings'
import PermissionSettings from './PermissionSettings'
import PersonaSettings from './PersonaSettings'
import type { ConfigResponse, PreferencesResponse, UIPreferences } from './types'
import DocSettings from './DocSettings'

export type SettingsTab = 'model' | 'docs' | 'appearance' | 'persona' | 'extension' | 'permission'

interface Props {
  config: ConfigResponse
  initialTab: SettingsTab
  onClose: () => void
  onPreview: (ui: UIPreferences) => void
  onSaved: (note: string) => void
  taskId: string
  docsVersion: number
  onNotice: (msg: string) => void
  /** 是否展示「模型设置」页签：模型运行入口为 true；Agent 设置入口为 false（模型走侧栏「模型运行」） */
  showModel?: boolean
  onInvokeSession?: (sessionId: string) => void
}

const TABS: Array<{ key: SettingsTab; label: string; desc: string; icon: React.ReactNode }> = [
  {
    key: 'model', label: '模型设置', desc: '端点 / 切换 / 推理',
    icon: <><rect x="7" y="7" width="10" height="10" rx="2" /><path d="M9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3" /></>,
  },
  {
    key: 'docs', label: '文档', desc: '按任务存放 / 上传 / 大纲',
    icon: <><path d="M6 2h8l4 4v14a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V3a1 1 0 0 1 1-1z" /><path d="M14 2v5h5" /></>,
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
    key: 'extension', label: '扩展中心', desc: '工作区 / 技能 / MCP',
    icon: <><path d="M12 2v4m0 12v4M2 12h4m12 0h4M4.9 4.9l2.8 2.8m8.6 8.6 2.8 2.8m0-14.2-2.8 2.8m-8.6 8.6-2.8 2.8" /><rect x="9" y="9" width="6" height="6" rx="1" /></>,
  },
  {
    key: 'permission', label: '权限与沙箱', desc: '档位 / 审批 / 实测',
    icon: <path d="M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z" />,
  },
]

export default function SettingsCenter({ config, initialTab, onClose, onPreview, onSaved,
                                          taskId, docsVersion, onNotice,
                                          showModel = true, onInvokeSession }: Props) {
  const [tab, setTab] = useState<SettingsTab>(initialTab)
  const [data, setData] = useState<PreferencesResponse | null>(null)
  const [error, setError] = useState('')
  const [shellVersion, setShellVersion] = useState('')
  const [enginePath, setEnginePath] = useState('')

  const visibleTabs = showModel ? TABS : TABS.filter((t) => t.key !== 'model')
  // 若从 Agent 设置入口打开（无模型页签）而 initialTab 恰好是 model，则回落到样式设置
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
      setError(`加载个人设置失败：${(e as Error).message}`)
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
      <div className="modal settings-modal" role="dialog" aria-label="个人设置">
        <div className="modal-head">
          <div>
            <h2>个人设置</h2>
            <p>模型、样式与画像都保存在本机，不会上传</p>
          </div>
          <button className="icon-btn" title="关闭（Esc）" onClick={onClose}>✕</button>
        </div>

        <div className="settings-layout">
          <nav className="settings-nav">
            {visibleTabs.map((t) => (
              <button key={t.key} className={tab === t.key ? 'on' : ''} onClick={() => setTab(t.key)}>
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
            {tab === 'docs' && <DocSettings taskId={taskId} docsVersion={docsVersion} onNotice={onNotice} />}
            {tab === 'appearance' && data && (
              <AppearanceSettings ui={data.ui} onPreview={onPreview}
                onSaved={(ui, note) => { onPreview(ui); onSaved(note); void load() }} />
            )}
            {tab === 'persona' && data && (
              <PersonaSettings data={data} onRefresh={() => void load()} onSaved={onSaved} />
            )}
            {tab === 'extension' && <ExtensionSettings onSaved={onSaved} taskId={taskId} onInvokeSession={onInvokeSession} />}
            {tab === 'permission' && <PermissionSettings onSaved={onSaved} />}
            {!data && tab !== 'model' && tab !== 'docs' && tab !== 'extension' && tab !== 'permission' && !error && <div className="list-empty">加载中…</div>}
          </div>
        </div>
      </div>
    </div>
  )
}
