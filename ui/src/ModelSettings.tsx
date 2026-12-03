import { useCallback, useEffect, useState } from 'react'
import { api } from './api'
import type {
  AvailableModelsResponse, ConfigResponse, ModelConfig, OpenCodeFreeModelsResponse, ProfilesResponse,
} from './types'

interface Props {
  config: ConfigResponse
  onSaved: (note: string) => void
}

/** 运行时预设：本地 + 常见联网大模型（均为 OpenAI 兼容端点） */
const PRESETS = [
  { label: 'llama.cpp', url: 'http://127.0.0.1:8080/v1', provider: 'llamacpp', model: '', ctx: 32768, key: false },
  { label: 'Ollama', url: 'http://127.0.0.1:11434/v1', provider: 'ollama', model: '', ctx: 32768, key: false },
  { label: 'vLLM', url: 'http://127.0.0.1:8000/v1', provider: 'openai_compatible', model: '', ctx: 32768, key: false },
]

/** 联网大模型预设（点击即填入端点/模型/上下文，随后填 API Key 即可） */
const CLOUD_PRESETS = [
  { label: 'DeepSeek', url: 'https://api.deepseek.com/v1', model: 'deepseek-chat', ctx: 65536, hint: 'deepseek-reasoner 可切换推理模型' },
  { label: '通义千问', url: 'https://dashscope.aliyuncs.com/compatible-mode/v1', model: 'qwen-plus', ctx: 131072, hint: '兼容模式端点' },
  { label: 'Kimi', url: 'https://api.moonshot.cn/v1', model: 'moonshot-v1-8k', ctx: 8192, hint: '上下文按所选模型调整' },
  { label: '智谱 GLM', url: 'https://open.bigmodel.cn/api/paas/v4', model: 'glm-4-flash', ctx: 128000, hint: 'OpenAI 兼容端点' },
  { label: 'OpenAI', url: 'https://api.openai.com/v1', model: 'gpt-4o-mini', ctx: 128000, hint: '需可访问海外网络' },
  { label: '硅基流动', url: 'https://api.siliconflow.cn/v1', model: 'Qwen/Qwen2.5-7B-Instruct', ctx: 32768, hint: '国内聚合平台' },
]

const initialForm = (config: ConfigResponse): ModelConfig => ({
  base_url: config.model.base_url,
  api_key: '', // 密钥只写：不回填脱敏值，留空表示沿用已保存密钥
  model_id: config.model.model_id,
  context_window: Number(config.model.context_window) || 32768,
  provider: config.model.provider || 'llamacpp',
  request_timeout: Number(config.model.request_timeout) || 600,
  reasoning: config.model.reasoning || 'off',
  context_mode: config.model.context_mode || 'auto',
  small_model_budget: Number(config.model.small_model_budget) || 16000,
  large_model_threshold: Number(config.model.large_model_threshold) || 65536,
})

/** 设置中心里的「模型」分区：档案切换 + 端点探测 + 联网大模型配置。 */
export default function ModelSettings({ config, onSaved }: Props) {
  const [form, setForm] = useState<ModelConfig>(() => initialForm(config))
  const [probeUrl, setProbeUrl] = useState(config.active_base_url || form.base_url)
  const [available, setAvailable] = useState<AvailableModelsResponse | null>(null)
  const [probing, setProbing] = useState(false)
  const [saving, setSaving] = useState(false)
  const [msg, setMsg] = useState('')
  const [showKey, setShowKey] = useState(false)
  const [profileId, setProfileId] = useState(config.active_profile || 'local')
  const [profileName, setProfileName] = useState('')
  const [profiles, setProfiles] = useState<ProfilesResponse | null>(null)
  const [activeId, setActiveId] = useState(config.active_profile || 'local')
  const [switching, setSwitching] = useState('')
  const [opencode, setOpencode] = useState<OpenCodeFreeModelsResponse | null>(null)
  const [opencodeLoading, setOpencodeLoading] = useState(false)
  const [opencodeSwitching, setOpencodeSwitching] = useState('')

  const set = <K extends keyof ModelConfig>(k: K, v: ModelConfig[K]) =>
    setForm((f) => ({ ...f, [k]: v }))

  const loadProfiles = useCallback(async () => {
    try {
      const r = await api.profiles()
      setProfiles(r)
      setActiveId(r.active)
    } catch { /* 档案接口不可用时静默降级为单配置 */ }
  }, [])

  const loadOpencode = useCallback(async () => {
    setOpencodeLoading(true)
    try {
      setOpencode(await api.opencodeFreeModels())
    } catch (e) {
      setOpencode({
        base_url: 'https://opencode.ai/zen/v1', anonymous: true, current_model: '',
        models: [], reachable: false, error: (e as Error).message,
        notice: '目录中的零价格模型可能限时开放，并受匿名额度、地区和数据政策限制。',
      })
    } finally {
      setOpencodeLoading(false)
    }
  }, [])

  const activateFreeModel = async (modelId: string) => {
    setOpencodeSwitching(modelId)
    setMsg('')
    try {
      const r = await api.activateOpencodeFreeModel(modelId)
      const fresh = await api.config()
      setForm(initialForm(fresh))
      setActiveId(r.active)
      setMsg(r.note || `已切换到 OpenCode 模型 ${modelId}`)
      onSaved(r.note || `已切换到 OpenCode 模型 ${modelId}`)
      await loadProfiles()
    } catch (e) {
      setMsg(`切换失败：${(e as Error).message}`)
    } finally {
      setOpencodeSwitching('')
    }
  }

  const probe = useCallback(async (url?: string, key?: string) => {
    setProbing(true)
    setMsg('')
    try {
      const candidateKey = key ?? form.api_key
      const r = await api.availableModels(url || probeUrl, candidateKey || undefined)
      setAvailable(r)
      if (url) setProbeUrl(url)
      if (!r.reachable) setMsg(`连接失败：${r.error || '端点不可达'}`)
      else setMsg(`已连通，发现 ${r.models.length} 个模型`)
    } catch (e) {
      setMsg(`探测失败：${(e as Error).message}`)
    } finally {
      setProbing(false)
    }
  }, [probeUrl, form.api_key])

  useEffect(() => { void probe(); void loadProfiles(); void loadOpencode() }, []) // eslint-disable-line react-hooks/exhaustive-deps
  // 切换档案或外部保存后刷新端点与参数；密钥输入始终留空
  useEffect(() => { setForm(initialForm(config)) }, [config])

  const pickModel = (id: string, ctx: number | null) => {
    set('model_id', id)
    if (ctx && ctx > 0) set('context_window', ctx)
    setMsg(`已选择模型 ${id}${ctx ? `（上下文 ${ctx}）` : ''}`)
  }

  const applyPreset = (p: { url: string; model: string; ctx: number; provider?: string; hint?: string }) => {
    setProbeUrl(p.url)
    set('base_url', p.url)
    set('provider', p.provider || 'openai_compatible')
    if (p.model) set('model_id', p.model)
    set('context_window', p.ctx)
    setMsg(p.hint ? `已填入配置 · ${p.hint}` : '已填入配置')
  }

  /** 保存为档案（不改当前生效配置） */
  const saveProfile = async () => {
    if (!profileId.trim() || !form.base_url.trim() || !form.model_id.trim()) {
      setMsg('档案 ID、端点地址和模型 ID 不能为空'); return
    }
    setSaving(true); setMsg('')
    try {
      const r = await api.saveProfile(profileId.trim(), profileName.trim() || profileId.trim(), form)
      setProfiles(r)
      setMsg(`已保存档案「${profileId.trim()}」；点击档案上的「启用」即可切换`)
    } catch (e) {
      setMsg(`保存档案失败：${(e as Error).message}`)
    } finally { setSaving(false) }
  }

  /** 切换到某个档案 */
  const activate = async (id: string) => {
    setSwitching(id); setMsg('')
    try {
      const r = await api.activateProfile(id)
      setActiveId(r.active)
      // 配置接口不返回真实密钥；留空输入表示继续使用服务端已保存值。
      const fresh = await api.config()
      setForm(initialForm(fresh))
      void probe(fresh.model.base_url, '')
      setMsg(r.note || `已切换到档案「${id}」`)
      onSaved(r.note || `已切换到 ${id}`)
      await loadProfiles()
    } catch (e) {
      setMsg(`切换失败：${(e as Error).message}`)
    } finally { setSwitching('') }
  }

  /** 直接保存并令当前配置生效 */
  const save = async () => {
    if (!form.base_url.trim() || !form.model_id.trim()) {
      setMsg('端点地址和模型 ID 不能为空')
      return
    }
    setSaving(true)
    setMsg('')
    try {
      const r = await api.setConfig(form)
      setMsg(r.note || '已保存')
      onSaved(r.note || '模型配置已生效')
    } catch (e) {
      setMsg(`保存失败：${(e as Error).message}`)
    } finally {
      setSaving(false)
    }
  }

  const isOpencode = form.provider === 'opencode'
  const isCloud = /^https?:\/\//.test(form.base_url) && !/127\.0\.0\.1|localhost/.test(form.base_url) && !isOpencode

  return (
    <div className="settings-panel">
      {config.mock && (
        <div className="mock-warn">
          当前以 Mock 模式运行（联调用）。配置可保存，但不会影响运行中的 Mock 模型；接真实模型请用非 --mock 方式启动引擎。
        </div>
      )}
      {config.connection && !config.connection.ok && (
        <div className="mock-warn" style={{ color: 'var(--red)' }}>
          模型连接异常：{config.connection.error || '未知错误'} · {config.connection.base_url} / {config.connection.model_id}
        </div>
      )}

      <ModelProfileCard />

      {/* OpenCode Zen 匿名免费模型 */}
      <section className="set-section">
        <div className="set-head-row">
          <div className="set-title">OpenCode Zen 匿名免费模型 <span className="set-title-tag">实时目录 · 无需密钥</span></div>
          <button className="mini-btn" disabled={opencodeLoading}
            onClick={() => void loadOpencode()}>{opencodeLoading ? '刷新中…' : '刷新目录'}</button>
        </div>
        {opencode?.reachable ? (
          <div className="model-list opencode-model-list">
            {opencode.models.length ? opencode.models.map((m) => {
              const active = config.model.provider === 'opencode' && config.model.model_id === m.id
              return (
                <button key={m.id} disabled={!!opencodeSwitching}
                  className={`model-option ${active ? 'selected' : ''}`}
                  onClick={() => void activateFreeModel(m.id)}>
                  <span className="mo-id">{m.name} <span className="free-badge">零价格</span></span>
                  <span className="mo-meta">
                    {m.id} · {m.context_window ? `${m.context_window} ctx` : '上下文未知'}
                    {m.is_multimodal ? ' · 图像输入' : ''}
                  </span>
                  <span className="mo-check">{opencodeSwitching === m.id ? '…' : active ? '✓' : '↗'}</span>
                </button>
              )
            }) : <div className="list-empty">当前目录没有输入和输出均零价的文本模型</div>}
          </div>
        ) : <div className="list-empty">{opencodeLoading ? '正在读取 OpenCode 实时目录…' : opencode?.error || 'OpenCode 目录暂不可用'}</div>}
        <p className="set-hint">{opencode?.notice || '目录中的零价格模型可能限时开放，并受匿名额度、地区和数据政策限制。'} 点击模型即保存独立档案并切换；目录可读取不代表匿名对话额度一定可用。请勿发送敏感或机密内容。</p>
      </section>

      {/* 配置档案 */}
      <section className="set-section">
        <div className="set-title">模型配置档案 <span className="set-title-tag">本地 / 联网一键切换</span></div>
        {profiles && (
          <div className="profile-list">
            {Object.entries(profiles.profiles).map(([id, p]) => (
              <div key={id} className={`profile-item ${id === activeId ? 'active' : ''}`}>
                <span className="profile-dot" />
                <span className="profile-info">
                  <b>{p.name}</b>
                  <small>{p.model.model_id} · {p.model.provider === 'opencode' ? 'OpenCode Zen' : p.model.provider === 'openai_compatible' ? 'OpenAI 兼容' : p.model.provider}</small>
                </span>
                {id === activeId ? (
                  <span className="profile-active">启用中</span>
                ) : (
                  <span className="profile-actions">
                    <button className="mini-btn primary" disabled={!!switching}
                      onClick={() => void activate(id)}>{switching === id ? '切换中…' : '启用'}</button>
                    {id !== 'local' && <button className="mini-btn danger" title="删除档案"
                      onClick={async () => {
                        try { const r = await api.deleteProfile(id); setProfiles(r); setMsg(`已删除档案 ${id}`) }
                        catch (e) { setMsg(`删除失败：${(e as Error).message}`) }
                      }}>✕</button>}
                  </span>
                )}
              </div>
            ))}
          </div>
        )}
        <div className="profile-save-row">
          <input value={profileId} onChange={(e) => setProfileId(e.target.value)} placeholder="档案 ID，如 deepseek" />
          <input value={profileName} onChange={(e) => setProfileName(e.target.value)} placeholder="显示名称（可选）" />
          <button className="btn" onClick={() => void saveProfile()} disabled={saving}>存为档案</button>
        </div>
        <p className="set-hint">档案保存在 data/config.json；API Key 仅存本机、界面脱敏显示。启用档案后立即重连并重新探测模型能力。</p>
      </section>

      {/* 联网大模型快捷预设 */}
      <section className="set-section">
        <div className="set-title">联网大模型预设 <span className="set-title-tag">需 API Key</span></div>
        <div className="cloud-grid">
          {CLOUD_PRESETS.map((c) => (
            <button key={c.label} className="cloud-card" title={c.hint || ''}
              onClick={() => applyPreset(c)}>
              <b>{c.label}</b><small>{c.model}</small>
            </button>
          ))}
        </div>
        <div className="preset-row">
          本地运行时：
          {PRESETS.map((p) => (
            <button key={p.label} className="chip-btn"
              onClick={() => applyPreset({ ...p, ctx: p.ctx, model: p.model, hint: '' })}>
              {p.label}
            </button>
          ))}
        </div>
      </section>

      {/* 可用模型探测 */}
      <section className="set-section">
        <div className="set-title">端点探测与模型选择</div>
        <div className="probe-row">
          <input value={probeUrl} onChange={(e) => setProbeUrl(e.target.value)}
            placeholder="http://127.0.0.1:8080/v1" />
          <button className="btn" onClick={() => void probe()} disabled={probing}>
            {probing ? '探测中…' : '测试连接'}
          </button>
        </div>
        {available && (
          <div className="model-list">
            {available.reachable ? (
              available.models.length ? available.models.map((m) => (
                <button key={m.id}
                  className={`model-option ${m.id === form.model_id ? 'selected' : ''}`}
                  onClick={() => pickModel(m.id, m.context_window)}>
                  <span className="mo-id">{m.id}</span>
                  <span className="mo-meta">
                    {m.context_window ? `${m.context_window} ctx` : '未知上下文'}
                    {m.is_multimodal ? ' · 多模态' : ''}
                    {m.owned_by ? ` · ${m.owned_by}` : ''}
                  </span>
                  {m.id === form.model_id && <span className="mo-check">✓</span>}
                </button>
              )) : <div className="list-empty">端点连通，但未返回模型（该服务可能未加载模型）</div>
            ) : <div className="list-empty">{available.error || '端点不可达'}</div>}
          </div>
        )}
      </section>

      {/* 连接配置 */}
      <section className="set-section">
        <div className="set-title">连接配置 {isCloud && <span className="set-title-tag cloud">联网端点</span>}</div>
        <div className="form-grid">
          <label className="field wide">
            <span>端点地址（OpenAI 兼容，含 /v1）</span>
            <input value={form.base_url} onChange={(e) => set('base_url', e.target.value)}
              placeholder="http://127.0.0.1:8080/v1" />
          </label>
          <label className="field">
            <span>模型 ID</span>
            <input value={form.model_id} onChange={(e) => set('model_id', e.target.value)}
              placeholder="qwen3.5-4b-Q4_K_M" />
          </label>
          <label className="field">
            <span>{isOpencode ? '匿名凭据' : 'API Key'} {isCloud && <b className="need-key">联网必填</b>}</span>
            <span className="key-input-wrap">
              <input type={showKey ? 'text' : 'password'} value={isOpencode ? 'public' : form.api_key}
                disabled={isOpencode}
                onChange={(e) => set('api_key', e.target.value)}
                placeholder={isOpencode ? 'public（OpenCode 匿名访问）' : config.model.api_key ? '已保存密钥（留空则不修改）' : isCloud ? 'sk-…' : 'local'} />
              <button className="key-eye" title={showKey ? '隐藏密钥' : '显示密钥'}
                onClick={() => setShowKey((v) => !v)}>{showKey ? '◉' : '◌'}</button>
            </span>
          </label>
          <label className="field">
            <span>运行时</span>
            <select value={form.provider} onChange={(e) => set('provider', e.target.value)}>
              <option value="llamacpp">llama.cpp</option>
              <option value="ollama">Ollama</option>
              <option value="openai_compatible">OpenAI 兼容 / vLLM / 云 API</option>
              <option value="opencode">OpenCode Zen（匿名免费）</option>
            </select>
          </label>
          <label className="field">
            <span>上下文窗口</span>
            <input type="number" min="512" step="512" value={form.context_window}
              onChange={(e) => set('context_window', Number(e.target.value))} />
          </label>
          <label className="field">
            <span>请求超时（秒）· 本地小模型建议 ≥600</span>
            <input type="number" min="10" step="10" value={form.request_timeout}
              onChange={(e) => set('request_timeout', Number(e.target.value))} />
          </label>
        </div>
        <p className="set-hint">提示：填好端点与 API Key 后先「测试连接」，确认可用再「存为档案」或「保存并重新连接」。联网配置会随请求发往对应服务商，请按服务商安全规范保管密钥。</p>
      </section>

      {/* 行为参数 */}
      <section className="set-section">
        <div className="set-title">上下文与推理策略</div>
        <div className="form-grid">
          <label className="field">
            <span>上下文模式</span>
            <select value={form.context_mode} onChange={(e) => set('context_mode', e.target.value)}>
              <option value="auto">自动（按画像判定）</option>
              <option value="small">小模型精算</option>
              <option value="large">大模型原生</option>
            </select>
          </label>
          <label className="field">
            <span>默认推理</span>
            <select value={form.reasoning} onChange={(e) => set('reasoning', e.target.value)}>
              <option value="off">关闭（省上下文）</option>
              <option value="auto">自动</option>
              <option value="on">开启</option>
            </select>
          </label>
          <label className="field">
            <span>小模型预算</span>
            <input type="number" min="512" step="512" value={form.small_model_budget}
              onChange={(e) => set('small_model_budget', Number(e.target.value))} />
          </label>
          <label className="field">
            <span>大模型判定阈值</span>
            <input type="number" min="4096" step="4096" value={form.large_model_threshold}
              onChange={(e) => set('large_model_threshold', Number(e.target.value))} />
          </label>
        </div>
        <p className="set-hint">上下文模式与推理也可在顶部控制条临时切换；此处设置的是启动默认值。</p>
      </section>

      <div className="panel-foot">
        {msg && <span className={`set-msg ${msg.includes('失败') ? 'err' : ''}`}>{msg}</span>}
        <span className="foot-spacer" />
        <button className="btn ghost" onClick={() => { setForm(initialForm(config)); setMsg('已放弃未保存的修改') }}>
          放弃修改
        </button>
        <button className="btn primary" onClick={() => void save()} disabled={saving}>
          {saving ? '保存中…' : '保存并重新连接'}
        </button>
      </div>
    </div>
  )
}

/** 模型画像 + 上下文预算拆解（原右侧 inspector「模型」页签内容，迁移至模型设置） */
export function ModelProfileCard() {
  const [prof, setProf] = useState<import('./types').ModelProfile | null>(null)
  const [mode, setMode] = useState('')
  const [budget, setBudget] = useState<import('./types').BudgetResponse | null>(null)

  useEffect(() => {
    void api.profile().then((p) => { setProf(p.profile); setMode(p.mode) }).catch(() => setProf(null))
    void api.budget().then(setBudget).catch(() => setBudget(null))
  }, [])

  return (
    <section className="set-section">
      <div className="set-title">模型画像与上下文预算</div>
      {prof ? (
        <div className="profile-grid">
          <div><span>模型</span><b title={prof.model_id}>{prof.model_id}</b></div>
          <div><span>运行时</span><b>{prof.provider}</b></div>
          <div><span>上下文策略</span><b>{mode === 'large' ? '大模型原生' : '小模型精算'}</b></div>
          <div><span>上下文窗口</span><b>{prof.context_window}</b></div>
          <div><span>工具调用</span><b>{prof.tool_call_support}</b></div>
          <div><span>视觉能力</span><b>{prof.is_multimodal ? '支持' : '不支持'}</b></div>
          <div><span>推理家族</span><b>{prof.reasoning_family || '—'}</b></div>
        </div>
      ) : <div className="doc-empty">未探测到模型画像（连接模型后自动刷新）</div>}
      {budget && budget.breakdown && budget.breakdown.mode !== 'large' && (
        <div className="budget-box">
          <div className="budget-head">
            <div className="budget-bar">
              <div className={`budget-bar-fill ${budget.breakdown.level}`}
                style={{ width: `${Math.min(100, budget.breakdown.ratio * 100)}%` }} />
            </div>
            <span className={`budget-level ${budget.breakdown.level}`}>{budget.breakdown.level}</span>
          </div>
          <div className="budget-grid">
            <div><span>窗口</span><b>{budget.breakdown.context_window}</b></div>
            <div><span>可用输入</span><b>{budget.breakdown.available_input}</b></div>
            <div><span>输出预留</span><b>−{budget.breakdown.output_reserve}</b></div>
            <div><span>工具 schema</span><b>−{budget.breakdown.tool_schema_tokens}</b></div>
            <div><span>安全边际</span><b>−{budget.breakdown.safety_margin}</b></div>
            <div><span>剩余额度</span><b>{budget.breakdown.headroom}</b></div>
          </div>
          <div className="budget-cal">
            校准系数 <b>×{budget.calibration.factor}</b>
            {budget.calibration.calibrated
              ? ` · 已采样 ${budget.calibration.samples} 次真实 usage`
              : ' · 等待首次真实 usage 反馈'}
          </div>
        </div>
      )}
    </section>
  )
}
