import { useCallback, useEffect, useRef, useState } from 'react'
import { api, openPath } from './api'
import type { ArtifactDiff, FsEntry, TerminalEntry } from './types'

/**
 * 右侧产物面板（L-22 / F-51 / F-52 / F-53 / F-54）：
 * 文件（工作目录树一层浏览）/ 预览（文本+图片）/ 改动（write/edit diff 绿增红删）/ 终端（命令输出回看）。
 * agent 首次写文件时由 App 自动展开「改动」标签；产物卡点击可定位预览。
 */

export type PanelTab = 'files' | 'preview' | 'diff' | 'terminal'

const IMG = /\.(png|jpe?g|webp|gif|bmp)$/i

function fmtSize(n: number): string {
  if (!n) return ''
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / 1024 / 1024).toFixed(1)} MB`
}

function DiffView({ d }: { d: ArtifactDiff }) {
  return (
    <div className="diff-file">
      <div className="diff-head" title={d.path}>
        <span className={`diff-kind ${d.kind}`}>{d.kind === 'write' ? '新建' : '编辑'}</span>
        <code>{d.path.split(/[\\/]/).pop()}</code>
        <span className="diff-stat">
          {d.kind === 'write' ? `+${d.added.length}` : `+${d.added.length} −${d.removed.length}`}
        </span>
        <button className="diff-open" onClick={() => void openPath(d.path)}>打开</button>
      </div>
      {d.kind === 'edit' && !!d.removed.length && (
        <div className="diff-lines">
          {d.removed.map((ln, i) => <div key={`r${i}`} className="diff-line del">{ln || '\u00a0'}</div>)}
        </div>
      )}
      {!!d.added.length && (
        <div className="diff-lines">
          {d.added.slice(0, 400).map((ln, i) => <div key={`a${i}`} className="diff-line add">{ln || '\u00a0'}</div>)}
        </div>
      )}
    </div>
  )
}

export default function SidePanel({ taskId, tab, onTab, onClose, onWidth, diffs, terminal, previewPath, onPreview }: {
  taskId: string
  tab: PanelTab
  onTab: (t: PanelTab) => void
  onClose: () => void
  onWidth: (w: number) => void
  diffs: ArtifactDiff[]
  terminal: TerminalEntry[]
  previewPath: string | null
  onPreview: (path: string) => void
}) {
  const [dir, setDir] = useState('')
  const [entries, setEntries] = useState<FsEntry[]>([])
  const [loadErr, setLoadErr] = useState('')
  const [preview, setPreview] = useState<{ path: string; kind: 'text' | 'image'; content?: string; dataUrl?: string; truncated?: boolean } | null>(null)
  const [previewErr, setPreviewErr] = useState('')
  const dragRef = useRef<{ startX: number; startW: number } | null>(null)
  const bodyRef = useRef<HTMLDivElement>(null)

  // 文件列表（引擎侧默认解析任务工作路径）
  const loadDir = useCallback(async (path: string) => {
    setLoadErr('')
    try {
      const r = await api.fsList(path, taskId)
      setEntries(r.entries || [])
      setDir(r.path)
    } catch (e) {
      setLoadErr((e as Error).message)
      setEntries([])
    }
  }, [taskId])

  useEffect(() => { if (tab === 'files') void loadDir(dir) /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [tab])

  // 预览加载
  useEffect(() => {
    if (tab !== 'preview' || !previewPath) return
    setPreviewErr('')
    if (IMG.test(previewPath)) {
      // 图片走 <img>，引擎返回 data URL
      api.fsRead(previewPath).then((r) => {
        if (r.kind === 'image' && r.data_url) setPreview({ path: r.path, kind: 'image', dataUrl: r.data_url })
        else setPreviewErr('无法加载图片')
      }).catch((e) => setPreviewErr((e as Error).message))
      return
    }
    api.fsRead(previewPath).then((r) => {
      if (r.kind === 'text') setPreview({ path: r.path, kind: 'text', content: r.content, truncated: r.truncated })
      else setPreviewErr('该文件类型暂不支持预览，请用系统程序打开')
    }).catch((e) => setPreviewErr((e as Error).message))
  }, [tab, previewPath])

  // 拖拽宽度（320–560）：拖动期间只改本元素变量，松手后上报并持久化，
  // 这样窄窗口下的 media query（min(var(--panel-w), 46vw)）仍然生效。
  const onDragStart = (e: React.MouseEvent) => {
    const startW = bodyRef.current?.offsetWidth || 400
    dragRef.current = { startX: e.clientX, startW }
    let last = startW
    const move = (ev: MouseEvent) => {
      if (!dragRef.current) return
      last = Math.min(560, Math.max(320, dragRef.current.startW - (ev.clientX - dragRef.current.startX)))
      bodyRef.current?.style.setProperty('--panel-w', `${last}px`)
    }
    const up = () => {
      dragRef.current = null
      window.removeEventListener('mousemove', move)
      window.removeEventListener('mouseup', up)
      bodyRef.current?.style.removeProperty('--panel-w')
      onWidth(last)
    }
    window.addEventListener('mousemove', move)
    window.addEventListener('mouseup', up)
  }

  const crumbs = dir ? dir.split(/[\\/]/).filter(Boolean) : []
  // 分隔符跟随真实路径风格：Windows 用反斜杠，其它平台用斜杠
  const sep = dir.includes('\\') ? '\\' : '/'

  return (
    <aside className="side-panel" ref={bodyRef} data-tab={tab}>
      <div className="panel-drag" onMouseDown={onDragStart} />
      <div className="panel-head">
        <div className="panel-tabs">
          <button className={tab === 'files' ? 'on' : ''} onClick={() => onTab('files')}>文件</button>
          <button className={tab === 'preview' ? 'on' : ''} onClick={() => onTab('preview')}>预览</button>
          <button className={tab === 'diff' ? 'on' : ''} onClick={() => onTab('diff')}>
            改动{diffs.length ? <em>{diffs.length}</em> : null}
          </button>
          <button className={tab === 'terminal' ? 'on' : ''} onClick={() => onTab('terminal')}>
            终端{terminal.length ? <em>{terminal.length}</em> : null}
          </button>
        </div>
        <button className="panel-close" title="收起面板" onClick={onClose}>✕</button>
      </div>
      <div className="panel-body">
        {tab === 'files' && (
          <>
            <div className="file-crumbs" title={dir}>
              {crumbs.map((c, i) => (
                <span key={i} className="crumb" onClick={() => void loadDir(crumbs.slice(0, i + 1).join(sep))}>{c}</span>
              ))}
            </div>
            {loadErr && <div className="panel-note">{loadErr}</div>}
            <div className="file-list">
              {entries.map((e) => (
                <button key={e.path} className={`file-row ${e.dir ? 'dir' : 'file'}`}
                  title={e.dir ? `打开目录 ${e.path}` : `预览 ${e.path}`}
                  onClick={() => e.dir ? void loadDir(e.path) : onPreview(e.path)}>
                  <span className="file-ico">{e.dir ? '▸' : '·'}</span>
                  <span className="file-name">{e.name}</span>
                  <span className="file-meta">{e.dir ? '' : fmtSize(e.size)}</span>
                </button>
              ))}
              {!entries.length && !loadErr && <div className="panel-note">空目录</div>}
            </div>
          </>
        )}
        {tab === 'preview' && (
          <>
            {previewErr && <div className="panel-note">{previewErr}</div>}
            {!previewPath && !previewErr && <div className="panel-note">点击「文件」列表或成果物卡查看预览</div>}
            {preview?.kind === 'image' && <img className="preview-img" src={preview.dataUrl} alt={preview.path} />}
            {preview?.kind === 'text' && <pre className="preview-text">{preview.content}{preview.truncated ? '\n\n…（内容过长已截断）' : ''}</pre>}
          </>
        )}
        {tab === 'diff' && (
          <>
            {diffs.length ? diffs.map((d, i) => <DiffView key={`${d.path}-${d.at}-${i}`} d={d} />)
              : <div className="panel-note">还没有文件改动。agent 写入或编辑文件后，这里以绿增红删展示。</div>}
          </>
        )}
        {tab === 'terminal' && (
          <>
            {terminal.length ? terminal.map((t, i) => (
              <div key={i} className="term-entry">
                <div className="term-cmd"><span className="exec-prompt">&gt;</span><code>{t.command}</code>
                  <button className="term-copy" onClick={() => void navigator.clipboard.writeText(t.lines.join('\n'))}>复制</button>
                </div>
                <div className={`term-out ${t.ok ? '' : 'fail'}`}>
                  {t.lines.length ? t.lines.slice(-200).map((ln, j) => <div key={j} className="exec-line">{ln || '\u00a0'}</div>) : '（无输出）'}
                </div>
              </div>
            )) : <div className="panel-note">还没有命令输出。agent 执行命令后会在这里回看全部输出。</div>}
          </>
        )}
      </div>
    </aside>
  )
}
