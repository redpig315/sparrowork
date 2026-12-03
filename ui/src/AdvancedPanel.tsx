/** 高级功能面板：Plan 模式 / 预算账本 / 子代理并行 / 沙箱·OCR·权限规则 / 自检。 */
import { useEffect, useRef, useState } from 'react'
import { api } from './api'
import type {
  AgentRunResult, LedgerSummary, OcrStatus, PermissionRule, PlanView,
  SandboxStatus, SelfCheckResult,
} from './types'

type Tab = 'plan' | 'ledger' | 'agents' | 'env'

interface Props {
  taskId: string
  sid: string
  onClose: () => void
  onNotice: (msg: string) => void
  onSessionCreated?: (id: string) => void
}

const ROLE_LABELS: Record<string, string> = {
  doc: '文档解析', code: '代码分析', plan: '规划', review: '审查',
}

export default function AdvancedPanel({ taskId, sid, onClose, onNotice, onSessionCreated }: Props) {
  const [tab, setTab] = useState<Tab>('plan')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [msg, setMsg] = useState('')

  // Plan
  const [plans, setPlans] = useState<PlanView[]>([])
  const [selected, setSelected] = useState<PlanView | null>(null)
  const [goal, setGoal] = useState('')
  const [feedback, setFeedback] = useState('')
  const [execLog, setExecLog] = useState<string[]>([])
  const [executing, setExecuting] = useState(false)
  const executeAbortRef = useRef<AbortController | null>(null)
  const executeRunIdRef = useRef<string | null>(null)
  const [planPermissions, setPlanPermissions] = useState<Array<Record<string, unknown>>>([])

  // 其他
  const [ledger, setLedger] = useState<LedgerSummary | null>(null)
  const [selfcheck, setSelfcheck] = useState<SelfCheckResult | null>(null)
  const [sandbox, setSandbox] = useState<SandboxStatus | null>(null)
  const [sandboxTest, setSandboxTest] = useState('')
  const [ocr, setOcr] = useState<OcrStatus | null>(null)
  const [rules, setRules] = useState<PermissionRule[]>([])
  const [agentGoal, setAgentGoal] = useState('')
  const [agentRoles, setAgentRoles] = useState<string[]>(['doc', 'code', 'review'])
  const [agentResult, setAgentResult] = useState<AgentRunResult | null>(null)

  const loadPlans = async () => {
    try {
      const r = await api.plans(taskId || undefined)
      setPlans(r.plans)
      if (selected) {
        const fresh = r.plans.find((p) => p.id === selected.id)
        if (fresh) setSelected(fresh)
      }
    } catch (e) { setError((e as Error).message) }
  }

  useEffect(() => {
    void loadPlans()
    void api.ledger().then(setLedger).catch(() => {})
    void api.sandbox().then(setSandbox).catch(() => {})
    void api.ocrStatus().then(setOcr).catch(() => {})
    void api.permissionRules().then((r) => setRules(r.rules || [])).catch(() => {})
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [taskId])

  const wrap = async (fn: () => Promise<void>) => {
    setBusy(true); setError(''); setMsg('')
    try { await fn() } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }

  const createPlan = () => wrap(async () => {
    if (!goal.trim()) throw new Error('请填写计划目标')
    const r = await api.createPlan(goal.trim(), sid, taskId)
    setSelected(r.plan); setGoal('')
    await loadPlans(); setMsg('计划已生成，等待审查')
  })

  const decide = (decision: string) => wrap(async () => {
    if (!selected) return
    const r = await api.decidePlan(selected.id, decision, feedback.trim())
    setSelected(r.plan); await loadPlans()
    setMsg(decision === 'approve' ? '已批准，可执行 Build' : decision === 'refuse' ? '已拒绝该计划' : '已记录反馈，可重新规划')
  })

  const regenerate = () => wrap(async () => {
    if (!selected) return
    if (!feedback.trim()) throw new Error('「继续规划」需要填写审查反馈')
    const r = await api.regeneratePlan(selected.id, feedback.trim())
    setSelected(r.plan); await loadPlans(); setMsg('已按反馈重新生成计划')
  })

  const stopExecute = () => {
    const runId = executeRunIdRef.current
    if (runId) void api.cancelRun(runId).catch(() => {})
    executeAbortRef.current?.abort()
  }

  const decidePlanPermission = async (requestId: string, decision: string) => {
    await api.decidePermission(requestId, decision)
    setPlanPermissions((prev) => prev.filter((p) => p.request_id !== requestId))
  }

  const execute = async () => {
    if (!selected || executing) return
    setExecuting(true); setExecLog([]); setError(''); setPlanPermissions([])
    executeRunIdRef.current = null
    const ctrl = new AbortController()
    executeAbortRef.current = ctrl
    try {
      await api.executePlan(selected.id, (event, data) => {
        if (event === 'start' && data.run_id) executeRunIdRef.current = String(data.run_id)
        if (event === 'permission_request' && data.request_id) {
          setPlanPermissions((prev) => [...prev, data])
        }
        const line = (() => {
          switch (event) {
            case 'plan_start': return `▶ ${String(data.text || '')}`
            case 'plan_step_start': return `  [${data.index}/${data.total}] ${String(data.title || '')}（风险 ${data.risk}）`
            case 'plan_step_end': return `  ✓ 步骤 ${data.index} ${data.ok ? '完成' : '失败'}：${String(data.summary || '').slice(0, 120)}`
            case 'plan_done': return `■ ${String(data.text || '')}`
            case 'notice': return `· ${String(data.text || '')}`
            case 'error': return `✗ ${String(data.text || '')}`
            case 'tool_end': return `    工具 ${String(data.name || '')} ${data.ok ? '成功' : '失败'}`
            case 'permission_request': return `    等待确认：${String(data.command || data.name || '')}`
            default: return ''
          }
        })()
        if (line) setExecLog((prev) => [...prev, line])
      }, ctrl.signal)
      await loadPlans()
    } catch (e) {
      if (!ctrl.signal.aborted) setError((e as Error).message)
    } finally {
      setExecuting(false)
      executeAbortRef.current = null
      executeRunIdRef.current = null
    }
  }

  const runSelfcheck = () => wrap(async () => {
    setSelfcheck(null)
    const r = await api.selfcheck()
    setSelfcheck(r)
    onNotice(r.message)
  })

  const runAgents = () => wrap(async () => {
    if (!agentGoal.trim()) throw new Error('请填写子代理总目标')
    setAgentResult(await api.runAgents(agentGoal.trim(), agentRoles, 3))
  })

  const saveRules = () => wrap(async () => {
    const clean = rules.filter((r) => r.tool.trim()).map((r) => ({ tool: r.tool.trim(), decision: r.decision }))
    await api.setPermissionRules(clean)
    const fresh = await api.permissionRules()
    setRules(fresh.rules || [])
    setMsg('权限规则已保存并立即生效')
  })

  const exportSession = () => wrap(async () => {
    if (!sid) throw new Error('请先选择一个会话')
    const d = await api.exportSession(sid)
    const blob = new Blob([JSON.stringify(d, null, 2)], { type: 'application/json' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url; a.download = `session-${sid}.json`; a.click()
    URL.revokeObjectURL(url)
    setMsg('会话已导出为 JSON')
  })

  const forkSession = () => wrap(async () => {
    if (!sid) throw new Error('请先选择一个会话')
    const r = await api.forkSession(sid)
    onSessionCreated?.(r.session_id)
    setMsg(`已创建分支会话 ${r.session_id}`)
  })

  return (
    <div className="adv-mask" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose() }}>
      <div className="adv-panel" role="dialog" aria-label="高级功能">
        <div className="adv-head">
          <div><h2>计划与高级能力</h2><p>Plan 模式 · 预算账本 · 子代理 · 沙箱 / OCR / 权限规则</p></div>
          <button className="icon-btn" onClick={onClose} title="关闭">✕</button>
        </div>
        <div className="adv-tabs">
          {([['plan', '计划审查'], ['ledger', '预算账本'], ['agents', '子代理'], ['env', '环境与自检']] as [Tab, string][])
            .map(([k, label]) => <button key={k} className={tab === k ? 'on' : ''} onClick={() => setTab(k)}>{label}</button>)}
        </div>

        <div className="adv-body">
          {error && <div className="adv-alert err">{error}</div>}
          {msg && <div className="adv-alert ok">{msg}</div>}

          {/* ---------- 计划 ---------- */}
          {tab === 'plan' && (
            <>
              <div className="adv-row">
                <input value={goal} onChange={(e) => setGoal(e.target.value)}
                  placeholder="计划目标，例如：梳理当前工作区的配置读取逻辑并给出改造方案" />
                <button className="btn primary" disabled={busy} onClick={() => void createPlan()}>生成计划</button>
              </div>
              <div className="adv-cols">
                <div className="adv-list">
                  <div className="adv-sub">计划列表（当前任务）</div>
                  {!plans.length && <div className="adv-empty">暂无计划，先填写目标生成一份</div>}
                  {plans.map((p) => (
                    <button key={p.id} className={`adv-item ${selected?.id === p.id ? 'on' : ''}`}
                      onClick={() => { setSelected(p); setExecLog([]) }}>
                      <b>{p.goal || p.id}</b>
                      <small>{p.status} · {p.plan?.steps?.length || 0} 步 · {p.updated_at}</small>
                    </button>
                  ))}
                </div>
                <div className="adv-detail">
                  {!selected ? <div className="adv-empty">选择左侧计划查看详情</div> : (
                    <>
                      <div className="adv-sub">状态：<b>{selected.status}</b> ｜ 决策：{selected.decision || '待审查'}</div>
                      <div className="adv-steps">
                        {(selected.plan?.steps || []).map((s) => (
                          <div key={s.id} className={`adv-step risk-${s.risk}`}>
                            <span className="adv-step-no">{s.id}</span>
                            <div><b>{s.title}</b><small>{s.action}</small>
                              <em>风险 {s.risk} · 工具 {(s.tools || []).join(', ') || '默认'} · {s.status || 'pending'}</em></div>
                          </div>
                        ))}
                      </div>
                      {!!selected.plan?.risks?.length && <div className="adv-note">风险点：{selected.plan.risks.join('；')}</div>}
                      {!!selected.plan?.files?.length && <div className="adv-note">涉及：{selected.plan.files.join('、')}</div>}
                      <textarea value={feedback} onChange={(e) => setFeedback(e.target.value)}
                        placeholder="审查意见（「继续规划」时必填，例如：把写操作单独拆成一步）" rows={2} />
                      <div className="adv-actions">
                        <button className="btn primary" disabled={busy} onClick={() => void decide('approve')}>批准</button>
                        <button className="btn" disabled={busy} onClick={() => void decide('keep_planning')}>继续规划</button>
                        <button className="btn" disabled={busy} onClick={() => void regenerate()}>按反馈重排</button>
                        <button className="btn danger" disabled={busy} onClick={() => void decide('refuse')}>拒绝</button>
                        {executing ? (
                          <button className="btn danger" onClick={stopExecute}>停止执行</button>
                        ) : (
                          <button className="btn" disabled={selected.status !== 'approved'}
                            onClick={() => void execute()}>执行 Build</button>
                        )}
                        <button className="btn ghost" onClick={() => void wrap(async () => {
                          if (selected) { await api.deletePlan(selected.id); setSelected(null); await loadPlans() }
                        })}>删除</button>
                      </div>
                      {!!planPermissions.length && <div className="adv-actions">
                        {planPermissions.map((p) => (
                          <span key={String(p.request_id)}>
                            {String(p.command || p.name || '高危操作')}：
                            <button className="btn" onClick={() => void decidePlanPermission(String(p.request_id), 'allow')}>允许</button>
                            <button className="btn danger" onClick={() => void decidePlanPermission(String(p.request_id), 'deny')}>拒绝</button>
                          </span>
                        ))}
                      </div>}
                      {!!execLog.length && <pre className="adv-log">{execLog.join('\n')}</pre>}
                    </>
                  )}
                </div>
              </div>
            </>
          )}

          {/* ---------- 账本 ---------- */}
          {tab === 'ledger' && (
            <>
              <div className="adv-row">
                <div className="adv-sub">按会话/模型持久化的真实 token 消耗（SQLite 账本）</div>
                <button className="btn" onClick={() => void api.ledger().then(setLedger)}>刷新</button>
              </div>
              {ledger && (
                <>
                  <div className="adv-kpis">
                    <div><span>调用次数</span><b>{ledger.calls}</b></div>
                    <div><span>输入 token</span><b>{ledger.prompt_tokens}</b></div>
                    <div><span>输出 token</span><b>{ledger.completion_tokens}</b></div>
                    <div><span>合计</span><b>{ledger.total_tokens}</b></div>
                  </div>
                  <div className="adv-sub">按模型</div>
                  <table className="adv-table"><thead><tr><th>模型</th><th>调用</th><th>token</th></tr></thead>
                    <tbody>{ledger.by_model.map((m, i) => <tr key={i}><td>{m.model_id || '(未知)'}</td><td>{m.calls}</td><td>{m.tokens}</td></tr>)}</tbody></table>
                  <div className="adv-sub">按会话（Top 20）</div>
                  <table className="adv-table"><thead><tr><th>会话</th><th>调用</th><th>token</th></tr></thead>
                    <tbody>{ledger.by_session.map((s, i) => <tr key={i}><td>{s.session_id}</td><td>{s.calls}</td><td>{s.tokens}</td></tr>)}</tbody></table>
                </>
              )}
            </>
          )}

          {/* ---------- 子代理 ---------- */}
          {tab === 'agents' && (
            <>
              <div className="adv-row">
                <input value={agentGoal} onChange={(e) => setAgentGoal(e.target.value)}
                  placeholder="总目标，例如：评估把配置读取改为集中式 config 模块的影响" />
                <button className="btn primary" disabled={busy} onClick={() => void runAgents()}>并行执行</button>
              </div>
              <div className="adv-chips">
                {Object.entries(ROLE_LABELS).map(([k, label]) => (
                  <button key={k} className={`chip-btn ${agentRoles.includes(k) ? 'on' : ''}`}
                    onClick={() => setAgentRoles((prev) => prev.includes(k) ? prev.filter((x) => x !== k) : [...prev, k])}>{label}</button>
                ))}
              </div>
              {agentResult && (
                <>
                  <div className="adv-note">并发 {agentResult.concurrency} · 成功 {agentResult.ok_count}/{agentResult.results.length} 路</div>
                  {agentResult.results.map((r) => (
                    <div key={r.role} className="adv-agent">
                      <b>{r.name}</b><small>{r.duration_ms} ms {r.ok ? '' : `· 失败：${r.error}`}</small>
                      <pre>{r.content || ''}</pre>
                    </div>
                  ))}
                  <div className="adv-sub">汇总结论</div><pre className="adv-log">{agentResult.summary}</pre>
                </>
              )}
            </>
          )}

          {/* ---------- 环境与自检 ---------- */}
          {tab === 'env' && (
            <>
              <div className="adv-sub">Windows OS 级沙箱（Job Object）</div>
              {sandbox && (
                <div className="adv-kpis">
                  <div><span>状态</span><b>{sandbox.enabled ? '已启用' : '未启用'}</b></div>
                  <div><span>后端</span><b>{sandbox.backend}</b></div>
                  <div><span>内存上限</span><b>{sandbox.memory_mb} MB</b></div>
                  <div><span>进程上限</span><b>{sandbox.max_processes}</b></div>
                </div>
              )}
              <div className="adv-actions">
                <button className="btn" disabled={busy} onClick={() => void wrap(async () => {
                  const r = await api.sandboxTest()
                  setSandboxTest(`输出：${r.content.trim()} ｜ Job 附加：${String((r.meta as Record<string, unknown>).sandbox_assigned ?? '?')} ｜ 退出码：${String((r.meta as Record<string, unknown>).code ?? '?')}`)
                })}>实测执行</button>
                <button className="btn" disabled={busy} onClick={() => void wrap(async () => {
                  await api.setSandbox({ enabled: !(sandbox?.enabled), memory_mb: sandbox?.memory_mb || 512 })
                  setSandbox(await api.sandbox())
                  setMsg('沙箱开关已切换')
                })}>{sandbox?.enabled ? '关闭沙箱' : '开启沙箱'}</button>
              </div>
              {sandboxTest && <div className="adv-note">{sandboxTest}</div>}
              {sandbox?.restricted_token_reason && <div className="adv-note">受限令牌：{sandbox.restricted_token_reason}</div>}

              <div className="adv-sub">推理开关自检</div>
              <div className="adv-actions"><button className="btn" disabled={busy} onClick={() => void runSelfcheck()}>运行自检</button></div>
              {selfcheck && <div className={`adv-alert ${selfcheck.effective ? 'ok' : 'err'}`}>{selfcheck.message}</div>}

              <div className="adv-sub">扫描件 OCR</div>
              {ocr && <div className={`adv-alert ${ocr.available ? 'ok' : 'err'}`}>
                {ocr.available ? `引擎：${ocr.engine}（${ocr.path}）` : ocr.message}
              </div>}

              <div className="adv-sub">per-tool 权限矩阵（支持通配符，如 mcp_*）</div>
              {rules.map((r, i) => (
                <div key={i} className="adv-row">
                  <input value={r.tool} placeholder="工具名或通配模式"
                    onChange={(e) => setRules((prev) => prev.map((x, j) => j === i ? { ...x, tool: e.target.value } : x))} />
                  <select value={r.decision}
                    onChange={(e) => setRules((prev) => prev.map((x, j) => j === i ? { ...x, decision: e.target.value as PermissionRule['decision'] } : x))}>
                    <option value="allow">allow 放行</option><option value="ask">ask 询问</option><option value="deny">deny 硬拒绝</option>
                  </select>
                  <button className="btn ghost" onClick={() => setRules((prev) => prev.filter((_, j) => j !== i))}>删除</button>
                </div>
              ))}
              <div className="adv-actions">
                <button className="btn" onClick={() => setRules((prev) => [...prev, { tool: '', decision: 'ask' }])}>添加规则</button>
                <button className="btn primary" disabled={busy} onClick={() => void saveRules()}>保存规则</button>
              </div>

              <div className="adv-sub">会话</div>
              <div className="adv-actions">
                <button className="btn" disabled={busy} onClick={() => void forkSession()}>创建分支（fork）</button>
                <button className="btn" disabled={busy} onClick={() => void exportSession()}>导出 JSON</button>
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  )
}
