import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api } from './api'
import type { RunEventRow, RunSummary } from './types'

/**
 * 轨迹视图（F-42 / A-07）：会话全部 run 按「轮 → 块 → 记录」三层展开。
 * 数据源为引擎 run_events（chat 与计划执行两条 SSE 流的全部事件均落库）。
 * 工具卡「反查轨迹」通过 highlightCall 定位含该 call_id 的 run 与记录。
 */

const EVENT_LABEL: Record<string, string> = {
  start: '开始',
  token: '回复',
  reasoning: '思考',
  notice: '提示',
  tool_start: '工具开始',
  tool_output: '工具输出',
  tool_end: '工具结束',
  permission_request: '等待确认',
  step_start: '分步开始',
  step_end: '分步结束',
  plan_start: '计划开始',
  plan_step_start: '计划步骤',
  plan_step_end: '计划步骤完',
  plan_done: '计划完成',
  message: '消息',
  final: '用量',
  done: '完成',
  error: '错误',
}

interface Block {
  kind: 'reply' | 'tool' | 'event'
  callId?: string
  name?: string
  title: string
  text: string
  events: RunEventRow[]
  match: boolean
}

function payloadCallId(p: Record<string, unknown>): string {
  return String(p.call_id || '')
}

/** 把一条 run 的事件流聚合成块：token/reasoning 聚为回复块，工具事件按 call_id 聚块。 */
function buildBlocks(events: RunEventRow[], highlight: string): Block[] {
  const blocks: Block[] = []
  const pushReply = (ev: RunEventRow) => {
    const last = blocks[blocks.length - 1]
    if (last && last.kind === 'reply') {
      last.text += String(ev.payload.text || '')
      last.events.push(ev)
    } else {
      blocks.push({ kind: 'reply', title: '模型输出', text: String(ev.payload.text || ''), events: [ev], match: false })
    }
  }
  const toolIdx = new Map<string, number>()
  for (const ev of events) {
    const p = ev.payload || {}
    const cid = payloadCallId(p)
    if (ev.event === 'token' || ev.event === 'reasoning') { pushReply(ev); continue }
    if (['tool_start', 'tool_output', 'tool_end', 'permission_request'].includes(ev.event) && cid) {
      const idx = toolIdx.get(cid)
      if (idx !== undefined) {
        const b = blocks[idx]
        b.events.push(ev)
        if (ev.event === 'tool_end') {
          b.title = `工具 ${String(p.name || b.name || '')} · ${p.ok ? '成功' : p.status === 'denied' ? '未执行' : '失败'}${p.duration_ms ? ` · ${p.duration_ms}ms` : ''}`
        }
        if (ev.event === 'permission_request') b.title = `等待确认 · ${String(p.command || p.title || p.name || '')}`
      } else {
        const name = String(p.name || '')
        const b: Block = {
          kind: 'tool', callId: cid, name,
          title: ev.event === 'permission_request'
            ? `等待确认 · ${String(p.command || p.title || name || '')}`
            : `工具 ${name}：${String(p.command || p.title || '')}`,
          text: ev.event === 'tool_output' ? String(p.text ?? '') : '',
          events: [ev], match: !!highlight && cid === highlight,
        }
        toolIdx.set(cid, blocks.length)
        blocks.push(b)
      }
      continue
    }
    // 其余事件逐条成块
    const label = EVENT_LABEL[ev.event] || ev.event
    let text = ''
    if (ev.event === 'start') text = `模式 ${String(p.mode || '')} · 推理 ${String(p.reasoning || 'off')}`
    else if (ev.event === 'notice' || ev.event === 'error') text = String(p.text || '')
    else if (ev.event === 'done') text = `本轮结束${p.steps ? ` · ${String(p.steps)} 步` : ''}`
    else if (ev.event === 'final') text = p.usage ? `输入 ${String((p.usage as Record<string, unknown>).used || 0)} / 总 ${String((p.usage as Record<string, unknown>).total || 0)} tok` : ''
    else if (ev.event === 'step_start') text = `文档分步 ${String(p.index)}/${String(p.total)}：${String(p.preview || '')}`
    else if (ev.event === 'step_end') text = `第 ${String(p.index)} 步完成：${String(p.summary || '')}`
    else if (ev.event === 'message') text = String(p.content ?? p.text ?? '')
    else text = Object.keys(p).length ? JSON.stringify(p, null, 1) : ''
    blocks.push({
      kind: 'event', title: label, text,
      events: [ev], match: !!highlight && (cid === highlight || JSON.stringify(p).includes(highlight)),
    })
  }
  return blocks
}

function EventBadge({ event }: { event: string }) {
  const cls = event === 'error' ? 'bad' : event === 'permission_request' ? 'warn'
    : event.startsWith('tool') ? 'tool' : event === 'done' || event === 'final' ? 'ok' : ''
  return <span className={`trace-badge ${cls}`}>{EVENT_LABEL[event] || event}</span>
}

function BlockView({ b, open, onToggle }: { b: Block; open: boolean; onToggle: () => void }) {
  return (
    <div className={`trace-block ${b.match ? 'hit' : ''} ${b.kind}`}>
      <div className="trace-block-head" role="button" tabIndex={0} aria-expanded={open}
        onClick={onToggle}
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onToggle() }
        }}>
        {b.kind === 'reply' ? <span className="trace-badge reply">回复</span> : <EventBadge event={b.events[0].event} />}
        <span className="trace-block-title">{b.title || '(空)'}</span>
        <span className="trace-caret">{open ? '▾' : '▸'}</span>
      </div>
      {open && (
        <div className="trace-block-body">
          {b.text && <pre className="trace-text">{b.text}</pre>}
          {!b.text && !b.events.some((e) => Object.keys(e.payload || {}).length) && <div className="trace-none">（无内容）</div>}
          {b.events.map((e) => {
            const hasDetail = Object.keys(e.payload || {}).length > 0
            return (
              <details key={e.id} className="trace-raw">
                <summary><EventBadge event={e.event} /> {e.created_at?.slice(11) || ''} · 原始记录</summary>
                {hasDetail && <pre>{JSON.stringify(e.payload, null, 2)}</pre>}
              </details>
            )
          })}
        </div>
      )}
    </div>
  )
}

export default function TraceView({ sid, highlightCall, busy }: {
  sid: string
  highlightCall: string | null
  busy: boolean
}) {
  const [runs, setRuns] = useState<RunSummary[]>([])
  const [openRun, setOpenRun] = useState<string | null>(null)
  const [cache, setCache] = useState<Record<string, RunEventRow[]>>({})
  const [openBlocks, setOpenBlocks] = useState<Set<string>>(new Set())
  const [filter, setFilter] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const highlighted = useRef(false)

  const loadRuns = useCallback(async () => {
    if (!sid) return
    setLoading(true)
    setError('')
    try {
      const r = await api.sessionRuns(sid)
      setRuns(r.runs || [])
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setLoading(false)
    }
  }, [sid])

  useEffect(() => { setRuns([]); setCache({}); setOpenRun(null); highlighted.current = false; void loadRuns() }, [loadRuns])

  const loadEvents = useCallback(async (runId: string) => {
    if (cache[runId]) return cache[runId]
    const r = await api.runEventsTyped(runId)
    const evs = r.events || []
    setCache((prev) => ({ ...prev, [runId]: evs }))
    return evs
  }, [cache])

  // 工具卡反查：高亮 call_id 时自动展开含它的 run
  useEffect(() => {
    if (!highlightCall || highlighted.current) return
    let cancelled = false
    ;(async () => {
      try {
        const r = await api.sessionRuns(sid, highlightCall)
        const hit = (r.runs || []).find((x) => x.has_call)
        if (!hit || cancelled) return
        highlighted.current = true
        setOpenRun(hit.run_id)
        const evs = await loadEvents(hit.run_id)
        if (cancelled) return
        const blocks = buildBlocks(evs, highlightCall)
        const show = new Set<string>()
        blocks.forEach((b, i) => { if (b.match || b.events.some((e) => (e.payload || {}).call_id === highlightCall)) show.add(String(i)) })
        setOpenBlocks(show)
      } catch { /* 静默 */ }
    })()
    return () => { cancelled = true }
  }, [highlightCall, sid, loadEvents])

  const toggleRun = (runId: string) => {
    setOpenRun((cur) => (cur === runId ? null : runId))
    void loadEvents(runId).catch((e) => setError((e as Error).message))
  }

  const toggleBlock = (key: string) => {
    setOpenBlocks((prev) => {
      const next = new Set(prev)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      return next
    })
  }

  const kw = filter.trim().toLowerCase()
  const filteredRuns = useMemo(() => runs, [runs]) // 轮级过滤交给事件块过滤，保持轮完整

  if (!sid) return <div className="trace-view"><div className="trace-empty">先选择或新建一个会话</div></div>

  return (
    <div className="trace-view">
      <div className="trace-toolbar">
        <span className="trace-title">执行轨迹 <em>{runs.length}</em> 轮</span>
        <input className="trace-filter" value={filter} onChange={(e) => setFilter(e.target.value)}
          placeholder="过滤事件块（关键词 / call_id）" />
        <button className="trace-refresh" title="刷新" onClick={() => void loadRuns()}>⟳</button>
      </div>
      <div className="trace-body">
        {loading && <div className="trace-empty">加载中…</div>}
        {error && <div className="trace-error">{error}</div>}
        {!loading && !filteredRuns.length && (
          <div className="trace-empty">本会话还没有执行记录。<span>发起一轮对话或计划执行后，这里会记录每一步。</span></div>
        )}
        {filteredRuns.map((r, i) => {
          const evs = cache[r.run_id]
          const blocks = evs ? buildBlocks(evs, highlightCall || '') : null
          const shownBlocks = blocks && kw
            ? blocks.filter((b) => b.title.toLowerCase().includes(kw) || b.text.toLowerCase().includes(kw)
              || b.events.some((e) => JSON.stringify(e.payload || {}).toLowerCase().includes(kw)))
            : blocks
          return (
            <div key={r.run_id} className={`trace-run ${openRun === r.run_id ? 'open' : ''}`}>
              <div className="trace-run-head" role="button" tabIndex={0} aria-expanded={openRun === r.run_id}
                onClick={() => toggleRun(r.run_id)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggleRun(r.run_id) }
                }}>
                <span className="trace-run-no">第 {i + 1} 轮</span>
                <span className="trace-run-time" title={r.started_at}>{r.started_at?.slice(5, 16) || ''}</span>
                <span className="trace-run-meta">{r.events} 条事件{r.has_call ? ' · 含目标工具' : ''}</span>
                <span className="trace-caret">{openRun === r.run_id ? '▾' : '▸'}</span>
              </div>
              {openRun === r.run_id && (
                <div className="trace-run-body">
                  {!evs && <div className="trace-empty">加载事件中…</div>}
                  {blocks && !shownBlocks?.length && <div className="trace-none">没有匹配「{filter}」的事件</div>}
                  {shownBlocks?.map((b, bi) => (
                    <BlockView key={bi} b={b}
                      open={openBlocks.has(String(bi)) || (!kw && !!highlightCall && b.match)}
                      onToggle={() => toggleBlock(String(bi))} />
                  ))}
                </div>
              )}
            </div>
          )
        })}
        {busy && <div className="trace-live">● 当前正在执行，结束后刷新可见完整轨迹</div>}
      </div>
    </div>
  )
}
