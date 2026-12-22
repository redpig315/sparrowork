import { useEffect, useState } from 'react'
import { api, chooseFile } from './api'
import type { WorkflowTemplate } from './types'

interface Props {
  onSaved: (note: string) => void
}

/** R18 工作流模板：声明式模板 + Plan 执行的启停管理。 */
export default function WorkflowSettings({ onSaved }: Props) {
  const [items, setItems] = useState<WorkflowTemplate[]>([])
  const [msg, setMsg] = useState('')
  const [busy, setBusy] = useState('')

  useEffect(() => {
    void api.workflows().then((r) => setItems(r.workflows))
      .catch((e) => setMsg(`加载失败：${(e as Error).message}`))
  }, [])

  const toggle = async (w: WorkflowTemplate) => {
    setBusy(w.id)
    try {
      const r = await api.toggleWorkflow(w.id, !w.enabled)
      setItems(r.workflows)
      onSaved(`工作流「${w.name}」已${w.enabled ? '禁用' : '启用'}`)
    } catch (e) {
      setMsg(`操作失败：${(e as Error).message}`)
    } finally {
      setBusy('')
    }
  }

  // R18：从本地 YAML 文件导入用户模板（与技能导入同构）
  const importYaml = async () => {
    setMsg('')
    try {
      const path = await chooseFile([{ name: '工作流模板', extensions: ['yaml', 'yml'] }])
      if (!path) return
      const r = await api.fsRead(path, 200000)
      if (r.kind !== 'text' || !r.content) throw new Error('文件不是文本或读取失败')
      const imp = await api.importWorkflow(r.content)
      setItems(imp.workflows)
      onSaved(`工作流「${imp.workflow.name}」已导入`)
    } catch (e) {
      setMsg(`导入失败：${(e as Error).message}`)
    }
  }

  return (
    <div className="settings-panel">
      <div className="persona-summary">
        <div className="persona-summary-head">
          <b>工作流模板</b>
          <span>声明式骨架 · 走 Plan 三态审批执行</span>
        </div>
        <p>
          模板只提供步骤骨架与工具白名单，执行仍由计划审批把关。对话中输入
          <code> /工作流 名称 </code>可主动唤醒；命中触发关键词时也会自动套用。
        </p>
      </div>

      <section className="set-section">
        <div className="set-title">已安装模板 <button type="button" className="chip-btn" onClick={() => void importYaml()}>📥 导入 YAML 模板</button></div>
        {items.length === 0 ? <div className="list-empty">暂无工作流模板</div> : (
          <div className="wf-list">
            {items.map((w) => (
              <div key={w.id} className="wf-item">
                <div className="wf-head">
                  <b>{w.name}</b>
                  <span className="wf-tag">{w.builtin ? '内置' : '自定义'}</span>
                  <span className="wf-tag">{w.risk}</span>
                  <span className="foot-spacer" />
                  <button className={`btn sm ${w.enabled ? '' : 'ghost'}`} disabled={busy === w.id}
                    onClick={() => void toggle(w)}>
                    {busy === w.id ? '…' : w.enabled ? '已启用' : '已禁用'}
                  </button>
                </div>
                <p className="wf-desc">{w.description}</p>
                <div className="wf-steps">
                  {w.steps_hint.map((s, i) => (
                    <span key={i} title={s.action}>{i + 1}. {s.title}</span>
                  ))}
                </div>
                {w.trigger_keywords.length > 0 && (
                  <p className="set-hint">触发关键词：{w.trigger_keywords.join('、')}</p>
                )}
              </div>
            ))}
          </div>
        )}
      </section>

      <div className="panel-foot">
        {msg && <span className={`set-msg ${msg.includes('失败') ? 'err' : ''}`}>{msg}</span>}
        <span className="foot-spacer" />
      </div>
    </div>
  )
}
