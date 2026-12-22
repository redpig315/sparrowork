import { useEffect, useState } from 'react'
import { api } from './api'
import type { UserProfileData, UserProfileResponse } from './types'

interface Props {
  onSaved: (note: string) => void
}

const IDENTITY: Array<{ key: string; label: string; placeholder: string }> = [
  { key: '昵称', label: '昵称', placeholder: '助手怎么称呼你' },
  { key: '称呼我为', label: '称呼我为', placeholder: '如：张工 / 老王' },
  { key: '头像', label: '头像', placeholder: '表情符号或图片标识（可选）' },
]
const PERSONA: Array<{ key: string; label: string; placeholder: string }> = [
  { key: '语气人设', label: '语气人设', placeholder: '如：严谨、干练' },
  { key: '回复详略', label: '回复详略', placeholder: '如：简洁 / 详细' },
  { key: '口头禅', label: '口头禅', placeholder: '可留空' },
]

/** R19 用户画像（自动提炼 + 手工编辑）：手工改过的字段会被锁定，自动提炼不再覆盖。 */
export default function UserProfileSettings({ onSaved }: Props) {
  const [data, setData] = useState<UserProfileResponse | null>(null)
  const [identity, setIdentity] = useState<Record<string, string>>({})
  const [persona, setPersona] = useState<Record<string, string>>({})
  const [autoDistill, setAutoDistill] = useState(true)
  const [saving, setSaving] = useState(false)
  const [msg, setMsg] = useState('')

  const apply = (r: UserProfileResponse) => {
    setData(r)
    setIdentity({ ...r.profile.identity })
    setPersona({ ...r.profile.persona })
    setAutoDistill(r.profile.auto_distill)
  }

  useEffect(() => {
    void api.userProfile().then(apply).catch((e) => setMsg(`加载失败：${(e as Error).message}`))
  }, [])

  const save = async () => {
    setSaving(true)
    setMsg('')
    try {
      apply(await api.saveUserProfile({ identity, persona, auto_distill: autoDistill }))
      onSaved('用户画像已保存，后续对话生效')
    } catch (e) {
      setMsg(`保存失败：${(e as Error).message}`)
    } finally {
      setSaving(false)
    }
  }

  const reset = async () => {
    if (!window.confirm('清空本机用户画像？自动提炼的画像也会一起清除。')) return
    setSaving(true)
    try {
      apply(await api.resetUserProfile())
      onSaved('用户画像已清空')
    } catch (e) {
      setMsg(`清空失败：${(e as Error).message}`)
    } finally {
      setSaving(false)
    }
  }

  const profile: UserProfileData | undefined = data?.profile
  return (
    <div className="settings-panel">
      <div className="persona-summary">
        <div className="persona-summary-head">
          <b>用户画像（跨任务自动提炼）</b>
          <span>纯本地存储 · 手工编辑的字段自动锁定</span>
        </div>
        <p>每轮对话后后台提炼身份、长期偏好与语气风格，注入对话让回答更贴合你。单次任务的临时信息不会写进画像。</p>
      </div>

      <section className="set-section">
        <div className="set-title">基础身份</div>
        <div className="form-grid">
          {IDENTITY.map((f) => (
            <label key={f.key} className="field">
              <span>{f.label}</span>
              <input value={identity[f.key] || ''} placeholder={f.placeholder}
                onChange={(e) => setIdentity((v) => ({ ...v, [f.key]: e.target.value }))} />
            </label>
          ))}
        </div>
      </section>

      <section className="set-section">
        <div className="set-title">语气与风格</div>
        <div className="form-grid">
          {PERSONA.map((f) => (
            <label key={f.key} className="field">
              <span>{f.label}</span>
              <input value={persona[f.key] || ''} placeholder={f.placeholder}
                onChange={(e) => setPersona((v) => ({ ...v, [f.key]: e.target.value }))} />
            </label>
          ))}
        </div>
        <label className="check-row" style={{ marginTop: 8 }}>
          <input type="checkbox" checked={autoDistill}
            onChange={(e) => setAutoDistill(e.target.checked)} />
          <span>开启自动提炼（关闭后只保留手工维护）</span>
        </label>
      </section>

      <section className="set-section">
        <div className="set-title">提炼出的角色与偏好</div>
        {profile?.roles.length ? (
          <div className="persona-tags">
            {profile.roles.map((r) => (
              <span key={r.role} title={(r.evidence || []).join('；')}>
                {r.role} · {Math.round((r.confidence || 0) * 100)}%
              </span>
            ))}
          </div>
        ) : <div className="list-empty">还没有提炼出稳定角色</div>}
        <div className="persona-tags" style={{ marginTop: 8 }}>
          {(profile?.preferences || []).map((p) => (
            <span key={p.key}>{p.key}：{p.value}{p.count ? ` ×${p.count}` : ''}</span>
          ))}
        </div>
        {profile?.manual_fields?.length ? (
          <p className="set-hint">已锁定字段：{profile.manual_fields.join('、')}</p>
        ) : null}
      </section>

      <section className="set-section">
        <div className="set-title">当前注入效果预览</div>
        <pre className="pa-content" style={{ maxHeight: 180 }}>{data?.prompt || '（画像为空，暂不注入）'}</pre>
      </section>

      <div className="panel-foot">
        {msg && <span className={`set-msg ${msg.includes('失败') ? 'err' : ''}`}>{msg}</span>}
        <span className="foot-spacer" />
        <button className="btn ghost" onClick={() => void reset()} disabled={saving}>清空画像</button>
        <button className="btn primary" onClick={() => void save()} disabled={saving}>
          {saving ? '保存中…' : '保存画像'}
        </button>
      </div>
    </div>
  )
}
