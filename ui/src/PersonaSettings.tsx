import { useEffect, useRef, useState } from 'react'
import { api } from './api'
import UserProfileSettings from './UserProfileSettings'
import type { CountItem, PersonaInfo, PreferencesResponse } from './types'

interface Props {
  data: PreferencesResponse
  onRefresh: () => void
  onSaved: (note: string) => void
}

const FIELDS: Array<{ key: keyof PersonaInfo; label: string; placeholder: string; wide?: boolean }> = [
  { key: 'name', label: '称呼', placeholder: '怎么称呼你（可选）' },
  { key: 'role', label: '角色 / 岗位', placeholder: '如：银行研发、数据分析师' },
  { key: 'domain', label: '熟悉领域', placeholder: '如：前端汇报、数据治理' },
  { key: 'tasks', label: '高频任务', placeholder: '如：总结文档、查调用链、生成清单', wide: true },
  { key: 'style', label: '回答偏好', placeholder: '如：先结论后细节、表格优先、中文', wide: true },
  { key: 'notes', label: '备注', placeholder: '其他希望助手记住的习惯', wide: true },
]

function DistBars({ items }: { items: CountItem[] }) {
  if (!items.length) return <div className="list-empty">暂无数据</div>
  const max = Math.max(...items.map((i) => i.count), 1)
  return (
    <div className="dist-bars">
      {items.map((i) => (
        <div key={i.name} className="dist-row">
          <span className="dist-name" title={i.name}>{i.name}</span>
          <div className="dist-track"><div style={{ width: `${(i.count / max) * 100}%` }} /></div>
          <b>{i.count}</b>
        </div>
      ))}
    </div>
  )
}

/** 设置中心里的「个人画像」分区：自动统计 + 手动补充。 */
export default function PersonaSettings({ data, onRefresh, onSaved }: Props) {
  const [form, setForm] = useState<PersonaInfo>(data.persona)
  const [saving, setSaving] = useState(false)
  const [msg, setMsg] = useState('')
  const [customRole, setCustomRole] = useState('')
  const [roleSaving, setRoleSaving] = useState(false)
  const avatarRef = useRef<HTMLInputElement>(null)

  useEffect(() => { setForm(data.persona) }, [data.persona])
  useEffect(() => {
    void api.config().then((c) => {
      const p = (c as unknown as { persona?: { custom_prompt?: string } }).persona
      setCustomRole(p?.custom_prompt || '')
    }).catch(() => undefined)
  }, [])

  const saveCustomRole = async () => {
    setRoleSaving(true)
    try {
      await api.saveConfig({ persona: { custom_prompt: customRole } })
      onSaved(customRole.trim() ? '自定义角色已保存，后续对话生效' : '自定义角色已清空')
    } catch (e) {
      setMsg(`保存失败：${(e as Error).message}`)
    } finally {
      setRoleSaving(false)
    }
  }

  const AVATAR_EMOJIS = ['🙂', '😎', '🧑‍💻', '👩‍💻', '🐱', '🐶', '🦊', '🐦', '🌟', '🚀', '🌸', '☕']

  const pickAvatarFile = (f: File | undefined) => {
    if (!f) return
    if (!f.type.startsWith('image/') || f.size > 512 * 1024) {
      setMsg('请选择 512KB 以内的图片文件')
      return
    }
    const reader = new FileReader()
    reader.onload = () => setForm((v) => ({ ...v, avatar: String(reader.result) }))
    reader.readAsDataURL(f)
  }

  const save = async () => {
    setSaving(true)
    setMsg('')
    try {
      await api.setPreferences({ persona: form })
      onSaved('个人画像已保存')
      onRefresh()
    } catch (e) {
      setMsg(`保存失败：${(e as Error).message}`)
    } finally {
      setSaving(false)
    }
  }

  const { stats } = data
  return (
    <div className="settings-panel persona-panel">
      <div className="persona-summary">
        <div className="persona-summary-head">
          <b>自动画像</b>
          <span>更新于 {data.updated_at} · 全部数据仅存本机</span>
        </div>
        <p>{data.summary}</p>
        <div className="persona-tags">
          {data.tags.map((t) => <span key={t}>{t}</span>)}
        </div>
      </div>

      <section className="set-section">
        <div className="set-title">使用统计</div>
        <div className="stat-grid">
          <div><b>{stats.sessions}</b><span>会话</span></div>
          <div><b>{stats.user_messages}</b><span>我的提问</span></div>
          <div><b>{stats.documents}</b><span>处理文档</span></div>
          <div><b>{stats.tool_calls}</b><span>工具调用</span></div>
          <div><b>{stats.avg_question_chars}</b><span>平均字数</span></div>
          <div><b title={stats.hour_label}>{stats.top_hours.length ? stats.top_hours.map((h) => `${h}时`).join('/') : '—'}</b><span>活跃时段</span></div>
        </div>
      </section>

      <section className="set-section">
        <div className="set-title">高频关键词</div>
        {stats.keywords.length ? (
          <div className="keyword-cloud">
            {stats.keywords.map((k) => <span key={k.word} title={`出现 ${k.count} 次`}>{k.word}<i>{k.count}</i></span>)}
          </div>
        ) : <div className="list-empty">对话再多一些就能提取关键词</div>}
      </section>

      <section className="set-section">
        <div className="set-title">习惯分布</div>
        <div className="dist-grid">
          <div><div className="set-title sub">文档类型</div><DistBars items={stats.doc_types} /></div>
          <div><div className="set-title sub">上下文模式</div><DistBars items={stats.modes} /></div>
          <div><div className="set-title sub">推理设置</div><DistBars items={stats.reasonings} /></div>
          <div><div className="set-title sub">常用工具</div><DistBars items={stats.tools} /></div>
        </div>
      </section>

      <section className="set-section">
        <div className="set-title">给你的建议</div>
        <ul className="persona-tips">
          {data.suggestions.map((s, i) => <li key={i}>{s}</li>)}
        </ul>
      </section>

      <section className="set-section">
        <div className="set-title">头像（顶栏与消息气泡显示）</div>
        <div className="avatar-picker">
          <div className="avatar-preview">
            {form.avatar
              ? (form.avatar.startsWith('data:image/')
                  ? <img src={form.avatar} alt="" />
                  : <span className="avatar-emoji">{form.avatar}</span>)
              : <span className="avatar-placeholder">未设置</span>}
          </div>
          <div className="avatar-emoji-grid">
            {AVATAR_EMOJIS.map((e) => (
              <button key={e} className={`avatar-emoji-btn ${form.avatar === e ? 'on' : ''}`}
                onClick={() => setForm((v) => ({ ...v, avatar: e }))}>{e}</button>
            ))}
          </div>
          <div className="avatar-actions">
            <button className="btn ghost sm" onClick={() => avatarRef.current?.click()}>上传图片</button>
            {form.avatar && <button className="btn ghost sm" onClick={() => setForm((v) => ({ ...v, avatar: '' }))}>清除</button>}
          </div>
          <input ref={avatarRef} type="file" accept="image/*" hidden
            onChange={(e) => pickAvatarFile(e.target.files?.[0])} />
        </div>
      </section>

      <section className="set-section">
        <div className="set-title">自定义角色设定（最高优先级人设）</div>
        <p className="set-hint">写一段「你是谁、怎么工作」的角色要求，每次对话都会作为系统指令注入，优先级高于个人画像与专家。留空则不生效。</p>
        <textarea rows={5} value={customRole}
          onChange={(e) => setCustomRole(e.target.value)}
          placeholder={'例：你是银行软件研发中心的资深工程师，回答时先给结论再给依据；涉及数据口径时必须先确认标准来源；输出用中文。'} />
        <div className="panel-foot">
          <span className="foot-spacer" />
          <button className="btn primary" onClick={() => void saveCustomRole()} disabled={roleSaving}>
            {roleSaving ? '保存中…' : '保存角色设定'}
          </button>
        </div>
      </section>

      <section className="set-section">
        <div className="set-title">手动补充（助手会据此调整回答方式）</div>
        <div className="form-grid">
          {FIELDS.map((f) => (
            <label key={f.key} className={`field ${f.wide ? 'wide' : ''}`}>
              <span>{f.label}</span>
              {f.key === 'notes' ? (
                <textarea rows={3} value={form[f.key]} placeholder={f.placeholder}
                  onChange={(e) => setForm((prev) => ({ ...prev, [f.key]: e.target.value }))} />
              ) : (
                <input value={form[f.key]} placeholder={f.placeholder}
                  onChange={(e) => setForm((prev) => ({ ...prev, [f.key]: e.target.value }))} />
              )}
            </label>
          ))}
        </div>
      </section>

      {/* R19 用户画像：跨任务自动提炼 + 手工锁定 */}
      <UserProfileSettings onSaved={onSaved} />

      <div className="panel-foot">
        {msg && <span className={`set-msg ${msg.includes('失败') ? 'err' : ''}`}>{msg}</span>}
        <span className="foot-spacer" />
        <button className="btn ghost" onClick={onRefresh}>刷新统计</button>
        <button className="btn primary" onClick={() => void save()} disabled={saving}>
          {saving ? '保存中…' : '保存画像'}
        </button>
      </div>
    </div>
  )
}
