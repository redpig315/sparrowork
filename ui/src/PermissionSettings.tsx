import { useCallback, useEffect, useState } from 'react'
import { api } from './api'
import type { EnvironmentInfo, SandboxStatus } from './types'

/**
 * A5：权限与沙箱设置页签。
 * 权限预设三档（沙箱模式）× 审批策略（超时/风险确认）× 始终允许清单 × 沙箱实测。
 * 所有数据来自引擎真实状态，不做本地假值。
 */

const PRESETS = [
  {
    key: 'readonly',
    label: '只读保护',
    desc: '仅允许读取与查看；所有写操作与命令执行都会被拦截。适合查阅资料、问答类任务。',
  },
  {
    key: 'workspace_write',
    label: '工作区内写入（推荐）',
    desc: '可在任务工作目录内读写文件、执行命令；危险命令必须人工确认。默认档位。',
  },
  {
    key: 'full_access',
    label: '完全访问',
    desc: '可读写全机任意路径并执行命令，不做路径越界拦截。仅在你完全信任任务时开启。',
  },
] as const

export default function PermissionSettings({ onSaved }: { onSaved: (note: string) => void }) {
  const [env, setEnv] = useState<EnvironmentInfo | null>(null)
  const [sandbox, setSandbox] = useState<SandboxStatus | null>(null)
  const [busy, setBusy] = useState(false)
  const [testing, setTesting] = useState(false)
  const [testResult, setTestResult] = useState<{ ok: boolean; content: string; meta: Record<string, unknown> } | null>(null)
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    try {
      const [e, s] = await Promise.all([api.environment(), api.sandbox()])
      setEnv(e)
      setSandbox(s)
      setError('')
    } catch (err) {
      setError(`加载失败：${(err as Error).message}`)
    }
  }, [])

  useEffect(() => { void load() }, [load])

  const patch = async (p: Partial<Pick<EnvironmentInfo, 'permission_preset' | 'confirm_high_risk' | 'confirm_medium_risk' | 'confirm_timeout'>>, note: string) => {
    setBusy(true)
    try {
      setEnv(await api.setPermission(p))
      onSaved(note)
    } catch (err) {
      setError(`保存失败：${(err as Error).message}`)
    } finally {
      setBusy(false)
    }
  }

  const clearAlways = async () => {
    if (!env?.always_allow.length) return
    if (!window.confirm(`清空全部 ${env.always_allow.length} 条「始终允许」规则？清空后对应操作将重新询问。`)) return
    setBusy(true)
    try {
      const r = await api.clearAlwaysAllow()
      onSaved(`已清空 ${r.always.length} 条规则`)
      await load()
    } catch (err) {
      setError(`清空失败：${(err as Error).message}`)
    } finally {
      setBusy(false)
    }
  }

  const runSandboxTest = async () => {
    setTesting(true)
    setTestResult(null)
    try {
      setTestResult(await api.sandboxTest())
    } catch (err) {
      setTestResult({ ok: false, content: (err as Error).message, meta: {} })
    } finally {
      setTesting(false)
    }
  }

  if (!env) return <div className="list-empty">{error || '加载中…'}</div>

  return (
    <div className="perm-settings">
      {error && <div className="mock-warn">{error}</div>}

      {/* 权限预设 */}
      <section className="detail-section">
        <div className="detail-head"><span>权限档位（沙箱模式）</span></div>
        <p className="perm-note">决定 agent「能碰哪儿」：读写范围与越界拦截策略。只读类工具（读取/搜索/列表）不受档位限制。</p>
        <div className="preset-list">
          {PRESETS.map((p) => (
            <button key={p.key}
              className={`preset-item ${env.permission_preset === p.key ? 'on' : ''}`}
              disabled={busy}
              onClick={() => {
                if (p.key === 'full_access' && !window.confirm('完全访问将允许 agent 读写全机任意路径并执行命令，确定开启？')) return
                void patch({ permission_preset: p.key }, `权限档位已切换：${p.label}`)
              }}>
              <span className="preset-radio" />
              <span className="preset-text"><b>{p.label}</b><small>{p.desc}</small></span>
            </button>
          ))}
        </div>
      </section>

      {/* 审批策略 */}
      <section className="detail-section">
        <div className="detail-head"><span>审批策略（危险命令确认）</span></div>
        <label className="check-row">
          <input type="checkbox" checked={env.confirm_high_risk} disabled={busy}
            onChange={(e) => void patch({ confirm_high_risk: e.target.checked }, '高危操作审批已更新')} />
          <span>高危操作必须人工确认（删除、格式化、批量改写等）<b className="rec">建议开启</b></span>
        </label>
        <label className="check-row">
          <input type="checkbox" checked={env.confirm_medium_risk} disabled={busy}
            onChange={(e) => void patch({ confirm_medium_risk: e.target.checked }, '中风险操作审批已更新')} />
          <span>中风险操作需要确认（工作区外的写操作等）</span>
        </label>
        <div className="timeout-row">
          <label>审批超时</label>
          <input type="number" min={10} max={600} value={env.confirm_timeout} disabled={busy}
            onChange={(e) => {
              const v = Math.max(10, Math.min(600, Number(e.target.value) || 180))
              setEnv({ ...env, confirm_timeout: v })
            }}
            onBlur={(e) => void patch({ confirm_timeout: Number(e.target.value) || 180 }, '审批超时已保存')} />
          <span>秒（超时按「拒绝」处理，已执行与未执行状态需人工核实）</span>
        </div>
      </section>

      {/* 始终允许清单 */}
      <section className="detail-section">
        <div className="detail-head">
          <span>始终允许清单 <em>{env.always_allow.length}</em><small>审批时点「始终允许」累积的规则</small></span>
          {!!env.always_allow.length && (
            <button className="btn ghost sm" disabled={busy} onClick={() => void clearAlways()}>全部清空</button>
          )}
        </div>
        {env.always_allow.length ? (
          <div className="always-list">
            {env.always_allow.map((a, i) => <code key={i} className="always-item">{a}</code>)}
          </div>
        ) : (
          <div className="plan-empty">暂无规则。审批卡点「始终允许」后会出现在这里。</div>
        )}
      </section>

      {/* 沙箱状态与实测 */}
      <section className="detail-section">
        <div className="detail-head">
          <span>沙箱状态</span>
          <button className="btn ghost sm" disabled={testing} onClick={() => void runSandboxTest()}>
            {testing ? '实测中…' : '实测一次'}
          </button>
        </div>
        {sandbox && (
          <div className="sandbox-info">
            <div className="detail-kv"><label>后端</label><span>{sandbox.backend}{sandbox.enabled ? '' : '（未启用）'}</span></div>
            <div className="detail-kv"><label>受限令牌</label>
              <span>{sandbox.restricted_token ? '✅ 已生效' : `⚠ 未生效：${sandbox.restricted_token_reason || '未知原因'}`}</span>
            </div>
            <div className="detail-kv"><label>资源限制</label>
              <span>内存 {sandbox.memory_mb} MB · 最大进程数 {sandbox.max_processes}</span>
            </div>
            {sandbox.note && <div className="detail-kv"><label>说明</label><span>{sandbox.note}</span></div>}
          </div>
        )}
        {testResult && (
          <div className={`sandbox-test ${testResult.ok ? 'ok' : 'fail'}`}>
            <b>{testResult.ok ? '✅ 沙箱实测通过' : '❌ 沙箱实测未通过'}</b>
            <pre>{testResult.content}</pre>
            {!!Object.keys(testResult.meta).length && (
              <small>{Object.entries(testResult.meta).map(([k, v]) => `${k}=${String(v)}`).join(' · ')}</small>
            )}
          </div>
        )}
      </section>
    </div>
  )
}
