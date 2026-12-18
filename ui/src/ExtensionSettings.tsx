import { useCallback, useEffect, useRef, useState } from 'react'
import { api, chooseFile, chooseFolder } from './api'
import type { EnvironmentInfo, ExpertInfo, MCPServerInfo, MCPView, SkillInfo } from './types'

interface Props {
  onSaved: (note: string) => void
  onInvokeSession?: (sessionId: string) => void
  taskId?: string
}

const SOURCE_LABEL: Record<string, string> = {
  data: '自建', project: '项目', workspace: '工作区', user: '用户',
}

const EMPTY_SKILL_FORM = { id: '', name: '', description: '', tags: '', body: '' }
const EMPTY_EXPERT_FORM = { id: '', name: '', description: '', prompt: '', tags: '', skills: [] as string[] }

export default function ExtensionSettings({ onSaved, onInvokeSession, taskId }: Props) {
  const [env, setEnv] = useState<EnvironmentInfo | null>(null)
  const [skills, setSkills] = useState<SkillInfo[]>([])
  const [mcp, setMcp] = useState<MCPView | null>(null)
  const [wsPath, setWsPath] = useState('')
  const [shell, setShell] = useState('auto')
  const [skillDetail, setSkillDetail] = useState<SkillInfo | null>(null)
  const [skillForm, setSkillForm] = useState({ ...EMPTY_SKILL_FORM })
  const [showSkillForm, setShowSkillForm] = useState(false)
  const [experts, setExperts] = useState<ExpertInfo[]>([])
  const [expertForm, setExpertForm] = useState({ ...EMPTY_EXPERT_FORM })
  const [showExpertForm, setShowExpertForm] = useState(false)
  const [mcpForm, setMcpForm] = useState({ id: '', transport: 'stdio', command: '', args: '', env: '', url: '' })
  const [mcpImportJson, setMcpImportJson] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const zipInputRef = useRef<HTMLInputElement>(null)

  const load = useCallback(async () => {
    try {
      const [e, s, m, x] = await Promise.all([api.environment(), api.skills(), api.mcpServers(), api.experts()])
      setEnv(e); setSkills(s); setMcp(m); setExperts(x)
      setWsPath(e.workspace_configured); setShell(e.shell)
      setError('')
    } catch (err) {
      setError(`加载扩展配置失败：${(err as Error).message}`)
    }
  }, [])

  useEffect(() => { void load() }, [load])

  const saveWorkspace = async () => {
    setBusy(true)
    try {
      const e = await api.setWorkspace(wsPath.trim(), shell)
      setEnv(e); onSaved('工作区已保存，文件工具立即生效')
    } catch (err) { setError((err as Error).message) }
    finally { setBusy(false) }
  }

  const savePermission = async (preset: string) => {
    try {
      const e = await api.setPermission(preset)
      setEnv(e); onSaved(`权限预设已切换为 ${preset}`)
    } catch (err) { setError((err as Error).message) }
  }

  const toggleConfirm = async (key: 'confirm_high_risk' | 'confirm_medium_risk', value: boolean) => {
    try {
      const e = await api.setPermission({ [key]: value })
      setEnv(e)
      onSaved(value ? '已开启执行确认：危险命令将先弹窗询问' : '已关闭执行确认：危险命令将自动执行')
    } catch (err) { setError((err as Error).message) }
  }

  const clearAlways = async () => {
    try {
      await api.clearAlwaysAllow()
      const e = await api.environment()
      setEnv(e); onSaved('已清空「始终允许」名单，后续命令将重新询问')
    } catch (err) { setError((err as Error).message) }
  }

  const toggleSkill = async (id: string) => {
    const ids = skills.filter((s) => (s.id === id ? !s.enabled : s.enabled)).map((s) => s.id)
    try {
      await api.setSkillsEnabled(ids)
      setSkills((prev) => prev.map((s) => s.id === id ? { ...s, enabled: !s.enabled } : s))
      onSaved('技能启用状态已保存')
    } catch (err) { setError((err as Error).message) }
  }

  const showSkill = async (id: string) => {
    try { setSkillDetail(await api.skill(id)) }
    catch (err) { setError((err as Error).message) }
  }

  const editSkill = async (id: string) => {
    try {
      const s = await api.skill(id)
      setSkillForm({ id: s.id, name: s.name, description: s.description, tags: s.tags.join(', '), body: s.body || '' })
      setShowSkillForm(true)
    } catch (err) { setError((err as Error).message) }
  }

  const saveSkillForm = async () => {
    if (!skillForm.name.trim()) { setError('技能名称不能为空'); return }
    setBusy(true)
    try {
      const tags = skillForm.tags.split(/[,，]/).map((t) => t.trim()).filter(Boolean)
      const payload = { name: skillForm.name.trim(), description: skillForm.description.trim(), body: skillForm.body, tags }
      if (skillForm.id) await api.updateSkill(skillForm.id, payload)
      else await api.createSkill(payload)
      setShowSkillForm(false); setSkillForm({ ...EMPTY_SKILL_FORM })
      setSkills(await api.skills())
      onSaved(skillForm.id ? '技能已更新' : '技能已创建')
    } catch (err) { setError((err as Error).message) }
    finally { setBusy(false) }
  }

  const removeSkill = async (id: string) => {
    if (!window.confirm('确定删除该技能？删除后不可恢复。')) return
    try {
      await api.deleteSkill(id)
      setSkills(await api.skills()); onSaved('技能已删除')
    } catch (err) { setError((err as Error).message) }
  }

  const invokeSkill = async (id: string) => {
    try {
      const r = await api.invokeSkill(id, taskId || '')
      if (onInvokeSession) onInvokeSession(r.session_id)
      onSaved('技能已单独调用：新会话已创建，输入内容即按该技能执行')
    } catch (err) { setError((err as Error).message) }
  }

  // ---------- 技能导入（zip / 文件夹，可携带脚本） ----------
  const importZip = async (f: File) => {
    setBusy(true)
    try {
      const r = await api.importSkillZip(f)
      setSkills(await api.skills())
      onSaved(`已从 zip 导入 ${r.count} 个技能`)
    } catch (err) { setError(`导入失败：${(err as Error).message}`) }
    finally { setBusy(false) }
  }

  const importFolder = async (closeForm = false) => {
    try {
      const path = await chooseFolder('')
      if (!path) return
      setBusy(true)
      if (closeForm) setShowSkillForm(false)
      const r = await api.importSkillFolder(path)
      setSkills(await api.skills())
      onSaved(`已从文件夹导入 ${r.count} 个技能（含脚本等全部文件）`)
    } catch (err) { setError(`导入失败：${(err as Error).message}`) }
    finally { setBusy(false) }
  }

  // 从本地 Markdown/SKILL.md 文件读取内容填充新建表单（支持 frontmatter 的 name/description）
  const fillFromMdFile = async () => {
    try {
      const path = await chooseFile([{ name: 'Markdown', extensions: ['md', 'markdown', 'txt'] }])
      if (!path) return
      const r = await api.fsRead(path, 200000)
      if (r.kind !== 'text' || !r.content) throw new Error('文件不是文本或读取失败')
      const content = r.content
      let name = ''; let description = ''; let body = content
      const fm = content.match(/^---\s*\r?\n([\s\S]*?)\r?\n---\s*\r?\n?/)
      if (fm) {
        for (const line of fm[1].split(/\r?\n/)) {
          const kv = line.match(/^(name|description)\s*:\s*(.+)$/)
          if (kv) { if (kv[1] === 'name') name = kv[2].trim().replace(/^["']|["']$/g, ''); else description = kv[2].trim().replace(/^["']|["']$/g, '') }
        }
        body = content.slice(fm[0].length)
      }
      if (!name) name = (path.split(/[\\/]/).pop() || '新技能').replace(/\.(md|markdown|txt)$/i, '')
      setSkillForm((f) => ({ ...f, name: f.name || name, description: f.description || description, body }))
      onSaved('已读取文件内容填充表单，可继续编辑后保存')
    } catch (err) { setError(`读取文件失败：${(err as Error).message}`) }
  }

  // ---------- 专家 ----------
  const editExpert = (e: ExpertInfo) => {
    setExpertForm({ id: e.id, name: e.name, description: e.description, prompt: e.prompt || '', tags: e.tags.join(', '), skills: e.skills })
    setShowExpertForm(true)
  }

  const saveExpertForm = async () => {
    if (!expertForm.name.trim()) { setError('专家名称不能为空'); return }
    if (!expertForm.prompt.trim()) { setError('专家提示词不能为空'); return }
    setBusy(true)
    try {
      const tags = expertForm.tags.split(/[,，]/).map((t) => t.trim()).filter(Boolean)
      const payload = {
        name: expertForm.name.trim(), description: expertForm.description.trim(),
        prompt: expertForm.prompt, tags, skills: expertForm.skills,
      }
      if (expertForm.id) await api.updateExpert(expertForm.id, payload)
      else await api.createExpert(payload)
      setShowExpertForm(false); setExpertForm({ ...EMPTY_EXPERT_FORM })
      setExperts(await api.experts())
      onSaved(expertForm.id ? '专家已更新' : '专家已创建')
    } catch (err) { setError((err as Error).message) }
    finally { setBusy(false) }
  }

  const removeExpert = async (id: string) => {
    if (!window.confirm('确定删除该专家？')) return
    try {
      await api.deleteExpert(id)
      setExperts(await api.experts()); onSaved('专家已删除')
    } catch (err) { setError((err as Error).message) }
  }

  const activateExpert = async (id: string | null) => {
    try {
      await api.activateExpert(id || 'deactivate')
      setExperts(await api.experts())
      const target = id ? experts.find((e) => e.id === id) : null
      onSaved(target ? `专家「${target.name}」已接管对话` : '已取消专家接管')
    } catch (err) { setError((err as Error).message) }
  }

  const parseEnvText = (text: string): Record<string, string> => {
    const env: Record<string, string> = {}
    for (const line of text.split(/\r?\n/)) {
      const t = line.trim()
      if (!t || !t.includes('=')) continue
      const k = t.slice(0, t.indexOf('=')).trim()
      const v = t.slice(t.indexOf('=') + 1).trim()
      if (k) env[k] = v
    }
    return env
  }

  const saveMcp = async () => {
    const f = mcpForm
    if (!f.id.trim()) { setError('MCP 服务需要填写 ID'); return }
    setBusy(true)
    try {
      const payload: Parameters<typeof api.saveMcpServer>[0] = {
        id: f.id.trim(), transport: f.transport, enabled: true,
      }
      if (f.transport === 'http') payload.url = f.url.trim()
      else {
        payload.command = f.command.trim()
        payload.args = f.args.split(/\s+/).filter(Boolean)
        const env = parseEnvText(f.env)
        if (Object.keys(env).length) payload.env = env
      }
      const m = await api.saveMcpServer(payload)
      setMcp(m)
      setMcpForm({ id: '', transport: 'stdio', command: '', args: '', env: '', url: '' })
      onSaved('MCP 服务已保存并连接')
    } catch (err) { setError((err as Error).message) }
    finally { setBusy(false) }
  }

  const importMcpJson = async () => {
    let obj: unknown
    try { obj = JSON.parse(mcpImportJson) }
    catch { setError('JSON 解析失败，请检查格式'); return }
    if (!obj || typeof obj !== 'object') { setError('配置内容不是有效的 JSON 对象'); return }
    const o = obj as Record<string, unknown>
    // 标准 mcpServers 包装格式：{"mcpServers": {...}}，直接交引擎批量导入
    if (o.mcpServers && typeof o.mcpServers === 'object') {
      setBusy(true)
      try {
        const m = await api.saveMcpServer(o as unknown as Parameters<typeof api.saveMcpServer>[0])
        setMcp(m)
        setMcpImportJson('')
        onSaved(`已导入 ${Object.keys(o.mcpServers as object).length} 个 MCP 服务`)
      } catch (err) { setError((err as Error).message) }
      finally { setBusy(false) }
      return
    }
    // 扁平单服务格式：{id, command/args/env} 或 {id, url}
    const flat = o as { id?: unknown; command?: unknown; url?: unknown }
    if (typeof flat.id === 'string' && flat.id.trim() && (flat.command || flat.url)) {
      setBusy(true)
      try {
        const m = await api.saveMcpServer(flat as unknown as Parameters<typeof api.saveMcpServer>[0])
        setMcp(m)
        setMcpImportJson('')
        onSaved(`MCP 服务「${flat.id}」已导入并连接`)
      } catch (err) { setError((err as Error).message) }
      finally { setBusy(false) }
      return
    }
    setError('无法识别的格式：需要 {"mcpServers": {...}} 包装格式，或含 id/command/url 的扁平格式')
  }

  const removeMcp = async (id: string) => {
    try { setMcp(await api.deleteMcpServer(id)); onSaved('MCP 服务已删除') }
    catch (err) { setError((err as Error).message) }
  }

  const reconnect = async () => {
    setBusy(true)
    try { setMcp(await api.reconnectMcp()); onSaved('已重新连接所有 MCP 服务') }
    catch (err) { setError((err as Error).message) }
    finally { setBusy(false) }
  }

  return (
    <div className="ext-settings">
      {error && <div className="mock-warn">{error}</div>}

      {/* 环境与工作区 */}
      <section className="set-section">
        <h3>运行环境与工作区</h3>
        <p className="set-hint">Agent 会先检测操作系统再选择对应 Shell；文件工具以工作区为根目录，避免路径越界。</p>
        {env ? (
          <>
            <div className="env-grid">
              <div className="env-item"><label>操作系统</label><b>{env.os_label}</b><small>{env.os_version}</small></div>
              <div className="env-item"><label>当前 Shell</label><b>{env.shell}</b><small>{env.machine}</small></div>
              <div className="env-item wide"><label>工作区目录</label><code>{env.workspace}</code></div>
            </div>
            <div className="field">
              <label>指定项目文件夹</label>
              <div className="workspace-picker">
                <input value={wsPath} onChange={(e) => setWsPath(e.target.value)}
                  placeholder="留空使用内置 data/workspace，例如 D:\code\myproject" />
                <button className="btn ghost" onClick={async () => {
                  try {
                    const path = await chooseFolder(wsPath)
                    if (path) setWsPath(path)
                  } catch (err) { setError(`选择文件夹失败：${(err as Error).message}`) }
                }}>浏览…</button>
              </div>
              <small>留空恢复默认；任务可单独覆盖此目录。相对路径基于项目根目录。</small>
            </div>
            <div className="field">
              <label>Shell 选择</label>
              <select value={shell} onChange={(e) => setShell(e.target.value)}>
                {env.shell_choices.map((c) => <option key={c} value={c}>{c === 'auto' ? '自动（推荐）' : c}</option>)}
              </select>
            </div>
            <div className="field">
              <label>权限预设</label>
              <div className="chip-row">
                {[
                  ['readonly', '只读'], ['workspace_write', '工作区可写'], ['full_access', '完全访问'],
                ].map(([k, label]) => (
                  <button key={k} className={`chip-btn ${env.permission_preset === k ? 'on' : ''}`}
                    onClick={() => void savePermission(k)}>{label}</button>
                ))}
              </div>
              <small>完全访问允许读取/修改工作区外的文件（如 D 盘其他目录），请按需开启。</small>
            </div>
            <div className="field">
              <label>危险命令执行确认</label>
              <div className="chip-row">
                <button className={`chip-btn ${env.confirm_high_risk ? 'on' : ''}`}
                  onClick={() => void toggleConfirm('confirm_high_risk', !env.confirm_high_risk)}>
                  {env.confirm_high_risk ? '已开启：先询问再执行' : '已关闭：自动执行'}
                </button>
                <button className={`chip-btn ${env.confirm_medium_risk ? 'on' : ''}`}
                  onClick={() => void toggleConfirm('confirm_medium_risk', !env.confirm_medium_risk)}>
                  {env.confirm_medium_risk ? '写操作也确认' : '写操作免确认'}
                </button>
              </div>
              <small>
                开启后，Shell 命令 / 删除等风险操作不再被直接拒绝，而是弹出确认卡；
                可「允许执行」「始终允许同类」或「拒绝」。确认等待 {env.confirm_timeout} 秒，超时自动取消。
                执行过程会在对话里以终端窗口逐行展示。
              </small>
              {!!env.always_allow?.length && (
                <div className="always-row">
                  <span>已始终允许：{env.always_allow.join('、')}</span>
                  <button className="chip-btn" onClick={() => void clearAlways()}>清空</button>
                </div>
              )}
            </div>
            <button className="btn primary" onClick={() => void saveWorkspace()} disabled={busy}>保存工作区</button>
          </>
        ) : <div className="list-empty">加载中…</div>}
      </section>

      {/* 技能 */}
      <section className="set-section">
        <div className="set-head-row">
          <h3>技能（SKILL.md）</h3>
          <div className="set-head-actions">
            <span className="set-count">{skills.filter((s) => s.enabled).length}/{skills.length} 已启用</span>
            <button className="btn ghost small" onClick={() => zipInputRef.current?.click()}>导入 ZIP</button>
            <button className="btn ghost small" onClick={() => void importFolder()} disabled={busy}>导入文件夹</button>
            <button className="btn ghost small" onClick={() => { setSkillForm({ ...EMPTY_SKILL_FORM }); setShowSkillForm(true) }}>+ 新建技能</button>
          </div>
        </div>
        <p className="set-hint">平时只登记名称与简介，用户输入命中时才注入全文，节省小模型上下文。「调用」会创建新会话并强制注入该技能。对话输入框支持 / 技能名 或 @ 选择技能唤醒。导入的 zip / 文件夹会连同脚本、模板等全部文件复制进技能目录，正文会自动列出可执行的脚本清单。</p>
        <input ref={zipInputRef} type="file" accept=".zip" style={{ display: 'none' }}
          onChange={(e) => { const f = e.target.files?.[0]; if (f) void importZip(f); e.target.value = '' }} />
        <div className="skill-list">
          {skills.map((s) => (
            <div key={s.id} className={`skill-row ${s.enabled ? 'on' : ''}`}>
              <label className="switch">
                <input type="checkbox" checked={s.enabled} onChange={() => void toggleSkill(s.id)} />
                <span />
              </label>
              <div className="skill-body">
                <b>{s.name}</b>
                <span className="skill-tag">{SOURCE_LABEL[s.source] || s.source}</span>
                <p>{s.description}</p>
                {!!s.tags.length && <div className="skill-tags">{s.tags.slice(0, 6).map((t) => <em key={t}>{t}</em>)}</div>}
              </div>
              <div className="skill-actions">
                <button className="btn ghost small" onClick={() => void showSkill(s.id)}>查看</button>
                <button className="btn ghost small" onClick={() => void invokeSkill(s.id)}>调用</button>
                {s.source === 'data' && (
                  <>
                    <button className="btn ghost small" onClick={() => void editSkill(s.id)}>编辑</button>
                    <button className="btn ghost small danger" onClick={() => void removeSkill(s.id)}>删除</button>
                  </>
                )}
              </div>
            </div>
          ))}
          {!skills.length && <div className="list-empty">未发现技能，可点击「+ 新建技能」创建</div>}
        </div>
      </section>

      {/* 专家 */}
      <section className="set-section">
        <div className="set-head-row">
          <h3>专家</h3>
          <button className="btn ghost small" onClick={() => { setExpertForm({ ...EMPTY_EXPERT_FORM }); setShowExpertForm(true) }}>+ 新建专家</button>
        </div>
        <p className="set-hint">专家 = 角色提示词 + 关联技能。激活后专家角色接管所有对话；对话内容命中专家名称/标签时会提示可激活（唤醒模式）。</p>
        <div className="skill-list">
          {experts.map((e) => (
            <div key={e.id} className={`skill-row ${e.active ? 'on' : ''}`}>
              <span className={`expert-badge ${e.active ? 'on' : ''}`}>{e.active ? '接管中' : '未激活'}</span>
              <div className="skill-body">
                <b>{e.name}</b>
                {e.builtin && <span className="skill-tag">内置</span>}
                <p>{e.description || '（无描述）'}</p>
                {!!e.skills.length && <small className="expert-skills">关联技能：{e.skills.join('、')}</small>}
              </div>
              <div className="skill-actions">
                {e.active
                  ? <button className="btn ghost small" onClick={() => void activateExpert(null)}>取消接管</button>
                  : <button className="btn ghost small" onClick={() => void activateExpert(e.id)}>激活</button>}
                {!e.builtin && (
                  <>
                    <button className="btn ghost small" onClick={() => editExpert(e)}>编辑</button>
                    <button className="btn ghost small danger" onClick={() => void removeExpert(e.id)}>删除</button>
                  </>
                )}
              </div>
            </div>
          ))}
          {!experts.length && <div className="list-empty">还没有专家，点击「+ 新建专家」创建角色包</div>}
        </div>
      </section>

      {/* MCP */}
      <section className="set-section">
        <div className="set-head-row">
          <h3>MCP 服务</h3>
          <button className="btn ghost small" onClick={() => void reconnect()} disabled={busy}>重新连接</button>
        </div>
        <p className="set-hint">接入 MCP 后，其工具会自动出现在助手的工具列表中。支持本地 stdio 进程与远程 HTTP（Streamable HTTP / SSE）。</p>
        <div className="mcp-list">
          {Object.entries(mcp?.servers || {}).map(([id, s]: [string, MCPServerInfo]) => (
            <div key={id} className="mcp-row">
              <div className="mcp-head">
                <b>{id}</b>
                <span className={`mcp-state ${s.connected ? 'ok' : 'fail'}`}>{s.connected ? '已连接' : '未连接'}</span>
                <button className="row-del" title="删除" onClick={() => void removeMcp(id)}>✕</button>
              </div>
              <small>{s.transport === 'http' ? s.url : `${s.command || ''} ${(s.args || []).join(' ')}`}</small>
              {!!s.tools.length && <div className="mcp-tools">工具：{s.tools.join('、')}</div>}
              {s.error && <div className="mcp-error">{s.error}</div>}
            </div>
          ))}
          {!Object.keys(mcp?.servers || {}).length && <div className="list-empty">尚未配置 MCP 服务</div>}
        </div>

        <div className="mcp-form">
          <div className="form-grid">
            <div className="field"><label>服务 ID</label><input value={mcpForm.id}
              onChange={(e) => setMcpForm({ ...mcpForm, id: e.target.value })} placeholder="filesystem" /></div>
            <div className="field"><label>传输方式</label>
              <select value={mcpForm.transport} onChange={(e) => setMcpForm({ ...mcpForm, transport: e.target.value })}>
                <option value="stdio">stdio（本地进程）</option>
                <option value="http">HTTP（远程服务）</option>
              </select>
            </div>
            {mcpForm.transport === 'http' ? (
              <div className="field wide"><label>服务地址 URL</label><input value={mcpForm.url}
                onChange={(e) => setMcpForm({ ...mcpForm, url: e.target.value })} placeholder="http://127.0.0.1:3000/mcp" /></div>
            ) : (
              <>
                <div className="field"><label>启动命令</label><input value={mcpForm.command}
                  onChange={(e) => setMcpForm({ ...mcpForm, command: e.target.value })} placeholder="npx 或 python" /></div>
                <div className="field wide"><label>参数（空格分隔）</label><input value={mcpForm.args}
                  onChange={(e) => setMcpForm({ ...mcpForm, args: e.target.value })} placeholder="-y @modelcontextprotocol/server-filesystem D:\\" /></div>
                <div className="field wide"><label>环境变量（每行 KEY=VALUE，可选）</label><input value={mcpForm.env}
                  onChange={(e) => setMcpForm({ ...mcpForm, env: e.target.value })} placeholder={'PYTHONPATH=D:/code/PKH'} /></div>
              </>
            )}
          </div>
          <button className="btn primary" onClick={() => void saveMcp()} disabled={busy}>添加并连接</button>

          <div className="field wide" style={{ marginTop: 10 }}>
            <label>粘贴配置 JSON 导入（兼容标准 mcpServers 格式，含环境变量）</label>
            <textarea
              value={mcpImportJson}
              onChange={(e) => setMcpImportJson(e.target.value)}
              placeholder={'{\n  "mcpServers": {\n    "pkh": {\n      "command": "python",\n      "args": ["-m", "pkg.mcp_server"],\n      "env": { "PYTHONPATH": "D:/code/PKH" }\n    }\n  }\n}'}
              rows={6}
              style={{ width: '100%', fontFamily: 'monospace', fontSize: 12 }}
            />
          </div>
          <button className="btn" onClick={() => void importMcpJson()} disabled={busy || !mcpImportJson.trim()}>解析并导入 JSON</button>
        </div>
        {mcp && <div className="set-count">已注册 MCP 工具：{mcp.total_tools} 个</div>}
      </section>

      {/* 技能全文弹层 */}
      {skillDetail && (
        <div className="modal-mask inner" onMouseDown={(e) => { if (e.target === e.currentTarget) setSkillDetail(null) }}>
          <div className="modal skill-modal">
            <div className="modal-head">
              <div><h2>{skillDetail.name}</h2><p>{skillDetail.description}</p></div>
              <button className="icon-btn" onClick={() => setSkillDetail(null)}>✕</button>
            </div>
            <div className="modal-body"><pre className="skill-body">{skillDetail.body}</pre></div>
          </div>
        </div>
      )}

      {/* 技能编辑弹层 */}
      {showSkillForm && (
        <div className="modal-mask inner" onMouseDown={(e) => { if (e.target === e.currentTarget) setShowSkillForm(false) }}>
          <div className="modal skill-modal">
            <div className="modal-head">
              <div><h2>{skillForm.id ? '编辑技能' : '新建技能'}</h2><p>SKILL.md 格式：名称/描述/标签 + Markdown 正文（正文即注入模型的角色说明）</p></div>
              <button className="icon-btn" onClick={() => setShowSkillForm(false)}>✕</button>
            </div>
            <div className="modal-body">
              <div className="field">
                <label>从现有内容快速填充（推荐：可携带脚本）</label>
                <div className="chip-row">
                  <button type="button" className="chip-btn" disabled={busy} onClick={() => void importFolder(true)}>📁 导入文件夹</button>
                  <button type="button" className="chip-btn" disabled={busy} onClick={() => { setShowSkillForm(false); zipInputRef.current?.click() }}>🗜 导入 ZIP</button>
                  <button type="button" className="chip-btn" disabled={busy} onClick={() => void fillFromMdFile()}>📄 读取 Markdown 文件</button>
                </div>
                <small>导入文件夹/ZIP 会整体复制到技能目录（脚本可被 agent 执行）；读取 Markdown 会把内容填进下方表单，可继续编辑。</small>
              </div>
              <div className="field"><label>名称 *</label>
                <input value={skillForm.name} onChange={(e) => setSkillForm({ ...skillForm, name: e.target.value })} placeholder="如：SQL 优化检查" /></div>
              <div className="field"><label>描述（命中关键词的依据）</label>
                <input value={skillForm.description} onChange={(e) => setSkillForm({ ...skillForm, description: e.target.value })} placeholder="何时该触发这个技能" /></div>
              <div className="field"><label>标签（逗号分隔）</label>
                <input value={skillForm.tags} onChange={(e) => setSkillForm({ ...skillForm, tags: e.target.value })} placeholder="sql, 性能" /></div>
              <div className="field"><label>技能正文</label>
                <textarea rows={12} value={skillForm.body} onChange={(e) => setSkillForm({ ...skillForm, body: e.target.value })}
                  placeholder={'# 技能说明\n\n你在此领域应遵循的工作方法…'} style={{ fontFamily: 'var(--mono)' }} /></div>
              <div className="modal-foot">
                <button className="btn ghost" onClick={() => setShowSkillForm(false)}>取消</button>
                <button className="btn primary" onClick={() => void saveSkillForm()} disabled={busy}>{skillForm.id ? '保存修改' : '创建技能'}</button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* 专家编辑弹层 */}
      {showExpertForm && (
        <div className="modal-mask inner" onMouseDown={(e) => { if (e.target === e.currentTarget) setShowExpertForm(false) }}>
          <div className="modal skill-modal">
            <div className="modal-head">
              <div><h2>{expertForm.id ? '编辑专家' : '新建专家'}</h2><p>角色提示词定义专家的工作方式；关联技能在专家接管时自动注入</p></div>
              <button className="icon-btn" onClick={() => setShowExpertForm(false)}>✕</button>
            </div>
            <div className="modal-body">
              <div className="field"><label>名称 *</label>
                <input value={expertForm.name} onChange={(e) => setExpertForm({ ...expertForm, name: e.target.value })} placeholder="如：银行数据治理专家" /></div>
              <div className="field"><label>描述</label>
                <input value={expertForm.description} onChange={(e) => setExpertForm({ ...expertForm, description: e.target.value })} placeholder="擅长领域（也是唤醒匹配依据）" /></div>
              <div className="field"><label>标签（逗号分隔，用于唤醒匹配）</label>
                <input value={expertForm.tags} onChange={(e) => setExpertForm({ ...expertForm, tags: e.target.value })} placeholder="数据标准, 落标, 一表通" /></div>
              <div className="field"><label>角色提示词 *</label>
                <textarea rows={8} value={expertForm.prompt} onChange={(e) => setExpertForm({ ...expertForm, prompt: e.target.value })}
                  placeholder={'你是…专家，擅长…。回答时遵循…'} style={{ fontFamily: 'var(--mono)' }} /></div>
              <div className="field"><label>关联技能</label>
                <div className="chip-row">
                  {skills.map((s) => (
                    <button key={s.id}
                      className={`chip-btn ${expertForm.skills.includes(s.id) ? 'on' : ''}`}
                      onClick={() => setExpertForm((f) => ({
                        ...f,
                        skills: f.skills.includes(s.id) ? f.skills.filter((x) => x !== s.id) : [...f.skills, s.id],
                      }))}>{s.name}</button>
                  ))}
                </div>
              </div>
              <div className="modal-foot">
                <button className="btn ghost" onClick={() => setShowExpertForm(false)}>取消</button>
                <button className="btn primary" onClick={() => void saveExpertForm()} disabled={busy}>{expertForm.id ? '保存修改' : '创建专家'}</button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
