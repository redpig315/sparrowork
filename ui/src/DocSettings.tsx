import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from './api'
import type { DocInfo } from './types'

/** 设置中心「文档」页签：文档以任务为维度存放，展示当前任务的文档并可上传/删除。 */
export default function DocSettings({ taskId, docsVersion, onNotice }: {
  taskId: string
  docsVersion: number
  onNotice: (msg: string) => void
}) {
  const [docs, setDocs] = useState<DocInfo[]>([])
  const [loading, setLoading] = useState(false)
  const [active, setActive] = useState<string>('')
  const [uploading, setUploading] = useState(0)
  const fileRef = useRef<HTMLInputElement>(null)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const list = await api.documents(taskId)
      setDocs(list.map((x) => ({
        ...(x as unknown as DocInfo),
        doc_id: String((x as Record<string, unknown>).doc_id || (x as Record<string, unknown>).id || ''),
        name: String((x as Record<string, unknown>).name || '未命名文件'),
      })))
    } catch (e) {
      onNotice(`文档列表加载失败：${(e as Error).message}`)
    } finally {
      setLoading(false)
    }
  }, [taskId, onNotice])

  useEffect(() => { void load() }, [load, docsVersion])

  const upload = async (file: File) => {
    setUploading((n) => n + 1)
    try {
      await api.upload(file, taskId)
      onNotice(`已上传 ${file.name}（归属当前任务）`)
      await load()
    } catch (e) {
      onNotice(`上传失败：${(e as Error).message}`)
    } finally {
      setUploading((n) => n - 1)
    }
  }

  const remove = async (d: DocInfo) => {
    try {
      await api.deleteDocument(d.doc_id)
      setActive((a) => (a === d.doc_id ? '' : a))
      onNotice(`已删除 ${d.name}`)
      await load()
    } catch (e) {
      onNotice(`删除失败：${(e as Error).message}`)
    }
  }

  const cur = docs.find((d) => d.doc_id === active)

  return (
    <div className="doc-settings">
      <div className="doc-note">
        文档按任务存放：这里只显示当前任务的文档；在对话输入框拖入/粘贴的文件也会自动归入当前任务。
      </div>
      <div className="doc-toolbar">
        <button className="doc-upload" onClick={() => fileRef.current?.click()} disabled={uploading > 0}>
          {uploading > 0 ? `解析中（${uploading}）…` : '上传文档'}
        </button>
        <span className="doc-count">共 {docs.length} 份</span>
        <button className="doc-reload" onClick={() => void load()} disabled={loading}>
          {loading ? '加载中…' : '刷新'}
        </button>
      </div>
      <input ref={fileRef} type="file" hidden multiple
        accept=".pdf,.doc,.docx,.ppt,.pptx,.xls,.xlsx,.xlsm,.txt,.md,.png,.jpg,.jpeg,.webp"
        onChange={(e) => {
          if (e.target.files) Array.from(e.target.files).forEach((f) => void upload(f))
          e.target.value = ''
        }} />
      <div className="doc-list">
        {docs.map((d) => (
          <div key={d.doc_id}
            className={`doc-row ${active === d.doc_id ? 'on' : ''}`}
            onClick={() => setActive((a) => (a === d.doc_id ? '' : d.doc_id))}>
            <span className={`file-badge ${d.type || 'txt'}`}>{(d.type || 'txt').slice(0, 3).toUpperCase()}</span>
            <span className="doc-info">
              <b title={d.name}>{d.name}</b>
              <small>{d.blocks ?? 0} 块 · 约 {d.total_tokens ?? d.tokens ?? 0} token</small>
            </span>
            <button className="doc-del" title="删除文档"
              onClick={(e) => { e.stopPropagation(); void remove(d) }}>删除</button>
          </div>
        ))}
        {!docs.length && !loading && (
          <div className="doc-empty">当前任务还没有文档<br /><span>点「上传文档」或在输入框拖入文件</span></div>
        )}
      </div>
      {cur && (
        <div className="doc-detail">
          <div className="doc-detail-title">文档详情：{cur.name}</div>
          {cur.preflight && (
            <div className={`preflight ${cur.preflight.over_limit ? 'over' : 'ok'}`}>{cur.preflight.hint}</div>
          )}
          {!!cur.outline?.length && (
            <>
              <div className="doc-sub">大纲</div>
              <ul className="outline">{cur.outline.slice(0, 16).map((t, i) => <li key={i}>{t}</li>)}</ul>
            </>
          )}
          {!!cur.chunk_plan?.length && (
            <>
              <div className="doc-sub">分步处理计划</div>
              <ol className="plan">
                {cur.chunk_plan.map((c) => <li key={c.index}>步骤 {c.index} · {c.tokens} token · {c.preview}</li>)}
              </ol>
            </>
          )}
        </div>
      )}
    </div>
  )
}
