import { useMemo } from 'react'

/**
 * 执行计划进度联动（F-43 / A-14）：任务规划步骤清单随执行勾选。
 * - 计划执行（Plan 模式）的 plan_step_start/end 事件直接驱动状态；
 * - 对话模式以 agent 汇报（notice 文本「步骤 N」）驱动：匹配到即标记进行中，
 *   本轮正常结束后标记完成。
 */

export interface PlanStepLite { title: string; detail?: string }

export default function PlanProgress({ steps, progress, busy, onOpenTask }: {
  steps: PlanStepLite[]
  progress: Record<number, 'running' | 'done' | 'skipped'>
  busy: boolean
  onOpenTask?: () => void
}) {
  const doneCount = useMemo(
    () => steps.filter((_, i) => progress[i] === 'done' || progress[i] === 'skipped').length,
    [steps, progress],
  )
  if (!steps.length) return null
  return (
    <div className="plan-progress" title="任务规划步骤随执行联动勾选（点击查看完整规划）">
      <button className="pp-label" onClick={onOpenTask}>
        规划 <b>{doneCount}/{steps.length}</b>
      </button>
      <div className="pp-steps">
        {steps.map((s, i) => {
          const st = progress[i] || 'todo'
          return (
            <span key={i} className={`pp-step ${st}`} title={`${s.title}${s.detail ? `：${s.detail}` : ''}`}>
              <i className="pp-mark">
                {st === 'done' ? '✓' : st === 'skipped' ? '↻' : st === 'running' ? '●' : i + 1}
              </i>
              <span className="pp-title">{s.title}</span>
              {st === 'running' && <em className="pp-live">{busy ? '进行中' : '待继续'}</em>}
              {st === 'skipped' && <em className="pp-live">已跳过</em>}
            </span>
          )
        })}
      </div>
    </div>
  )
}
