import { useEffect, useState } from 'react'
import { api } from './api'
import type { UIPreferences } from './types'

interface Props {
  ui: UIPreferences
  onPreview: (ui: UIPreferences) => void
  onSaved: (ui: UIPreferences, note: string) => void
}

export const DEFAULT_UI: UIPreferences = {
  theme: 'light',
  accent: 'blue',
  font_scale: 100,
  density: 'comfortable',
  sidebar_width: 248,
  inspector_width: 288,
  send_with: 'enter',
  show_budget: true,
}

const THEMES: Array<{ value: UIPreferences['theme']; label: string; desc: string }> = [
  { value: 'light', label: '浅色', desc: '默认 · 明亮清爽' },
  { value: 'dark', label: '深色', desc: '夜间 · 低亮度' },
  { value: 'sepia', label: '米色', desc: '护眼 · 纸张感' },
]

const ACCENTS: Array<{ value: UIPreferences['accent']; label: string; color: string }> = [
  { value: 'blue', label: '蓝色', color: '#3568d4' },
  { value: 'purple', label: '紫色', color: '#6d4de0' },
  { value: 'green', label: '绿色', color: '#238b62' },
  { value: 'orange', label: '橙色', color: '#d97a20' },
]

const DENSITIES: Array<{ value: UIPreferences['density']; label: string; desc: string }> = [
  { value: 'compact', label: '紧凑', desc: '一屏更多内容' },
  { value: 'comfortable', label: '标准', desc: '默认间距' },
  { value: 'spacious', label: '宽松', desc: '留白更多' },
]

/** 设置中心里的「样式设置」分区：改动即时预览，保存后写入本地配置。 */
export default function AppearanceSettings({ ui, onPreview, onSaved }: Props) {
  const [form, setForm] = useState<UIPreferences>(ui)
  const [saving, setSaving] = useState(false)
  const [msg, setMsg] = useState('')

  useEffect(() => { setForm(ui) }, [ui])

  const change = <K extends keyof UIPreferences>(key: K, value: UIPreferences[K]) => {
    const next = { ...form, [key]: value }
    setForm(next)
    onPreview(next)
    setMsg('已实时预览，记得点保存')
  }

  const save = async () => {
    setSaving(true)
    setMsg('')
    try {
      const data = await api.setPreferences({ ui: form })
      onSaved(data.ui, '样式设置已保存')
    } catch (e) {
      setMsg(`保存失败：${(e as Error).message}`)
    } finally {
      setSaving(false)
    }
  }

  const reset = async () => {
    setForm(DEFAULT_UI)
    onPreview(DEFAULT_UI)
    try {
      const data = await api.setPreferences({ ui: DEFAULT_UI })
      onSaved(data.ui, '已恢复默认样式')
    } catch (e) {
      setMsg(`恢复失败：${(e as Error).message}`)
    }
  }

  return (
    <div className="settings-panel">
      <section className="set-section">
        <div className="set-title">主题</div>
        <div className="choice-grid three">
          {THEMES.map((t) => (
            <button key={t.value} className={`choice-card ${form.theme === t.value ? 'selected' : ''}`}
              onClick={() => change('theme', t.value)}>
              <span className={`theme-swatch ${t.value}`}><i /><i /><i /></span>
              <b>{t.label}</b>
              <small>{t.desc}</small>
            </button>
          ))}
        </div>
      </section>

      <section className="set-section">
        <div className="set-title">强调色</div>
        <div className="accent-row">
          {ACCENTS.map((a) => (
            <button key={a.value}
              className={`accent-chip ${form.accent === a.value ? 'selected' : ''}`}
              onClick={() => change('accent', a.value)}>
              <span style={{ background: a.color }} />
              {a.label}
            </button>
          ))}
        </div>
      </section>

      <section className="set-section">
        <div className="set-title">布局与字号</div>
        <div className="form-grid">
          <label className="field wide">
            <span>界面字号 <b className="val">{form.font_scale}%</b></span>
            <input type="range" min="90" max="120" step="5" value={form.font_scale}
              onChange={(e) => change('font_scale', Number(e.target.value))} />
          </label>
          <label className="field wide">
            <span>左侧会话栏宽度 <b className="val">{form.sidebar_width}px</b></span>
            <input type="range" min="200" max="360" step="8" value={form.sidebar_width}
              onChange={(e) => change('sidebar_width', Number(e.target.value))} />
          </label>
          <label className="field wide">
            <span>右侧检查器宽度 <b className="val">{form.inspector_width}px</b></span>
            <input type="range" min="240" max="400" step="8" value={form.inspector_width}
              onChange={(e) => change('inspector_width', Number(e.target.value))} />
          </label>
        </div>
        <div className="set-title sub">内容密度</div>
        <div className="choice-grid three">
          {DENSITIES.map((d) => (
            <button key={d.value} className={`choice-card text ${form.density === d.value ? 'selected' : ''}`}
              onClick={() => change('density', d.value)}>
              <b>{d.label}</b><small>{d.desc}</small>
            </button>
          ))}
        </div>
      </section>

      <section className="set-section">
        <div className="set-title">交互习惯</div>
        <div className="form-grid">
          <label className="field">
            <span>发送消息快捷键</span>
            <select value={form.send_with} onChange={(e) => change('send_with', e.target.value as UIPreferences['send_with'])}>
              <option value="enter">Enter 发送 · Shift+Enter 换行</option>
              <option value="ctrl_enter">Ctrl+Enter 发送 · Enter 换行</option>
            </select>
          </label>
          <label className="field checkbox-field">
            <span>显示上下文预算条</span>
            <label className="switch-row">
              <input type="checkbox" checked={form.show_budget}
                onChange={(e) => change('show_budget', e.target.checked)} />
              <span>{form.show_budget ? '显示' : '隐藏'}</span>
            </label>
          </label>
        </div>
      </section>

      <div className="panel-foot">
        {msg && <span className={`set-msg ${msg.includes('失败') ? 'err' : ''}`}>{msg}</span>}
        <span className="foot-spacer" />
        <button className="btn ghost" onClick={() => void reset()}>恢复默认</button>
        <button className="btn primary" onClick={() => void save()} disabled={saving}>
          {saving ? '保存中…' : '保存样式'}
        </button>
      </div>
    </div>
  )
}
