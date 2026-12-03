/**
 * 轻量 Markdown 渲染器（无外部依赖，离线可用）。
 * 支持：标题 / 粗斜体 / 删除线 / 行内代码 / 代码块（含轻量高亮与复制）/
 * 无序与有序列表（含嵌套）/ 任务列表 / 引用 / 表格 / 分割线 / 链接。
 * 流式输出时容忍未闭合的 ```、表格、列表，不会整段崩掉。
 */
import { useMemo, useState } from 'react'
import type { ReactNode } from 'react'

/* ---------- 行内解析 ---------- */

//inline code 先占位，避免其中的 * _ ` 被当作强调
const INLINE_CODE = /\u0000IC(\d+)\u0000/g

function escapeHtml(s: string): string {
  // 仅用于高亮后 dangerouslySetInnerHTML；先转义，杜绝注入
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
}

function inlineTokens(text: string): string {
  // 返回 HTML 字符串（内容已转义）
  const codes: string[] = []
  let work = text.replace(/`([^`]+)`/g, (_m, c) => {
    codes.push(escapeHtml(c))
    return `\u0000IC${codes.length - 1}\u0000`
  })
  work = escapeHtml(work)
  work = work
    .replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (_m, label, href) => {
      const safe = /^(https?:|mailto:|\/|#)/i.test(href) ? href : '#'
      return `<a href="${safe}" target="_blank" rel="noopener noreferrer">${label}</a>`
    })
    .replace(/\*\*\*([^*]+)\*\*\*/g, '<strong><em>$1</em></strong>')
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
    .replace(/__([^_]+)__/g, '<strong>$1</strong>')
    .replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>')
    .replace(/(^|[^_])_([^_\n]+)_/g, '$1<em>$2</em>')
    .replace(/~~([^~]+)~~/g, '<del>$1</del>')
  return work.replace(INLINE_CODE, (_m, i) => `<code class="md-inline-code">${codes[Number(i)]}</code>`)
}

/* ---------- 代码高亮（轻量关键字着色） ---------- */

const KEYWORDS: Record<string, string[]> = {
  python: ['def', 'class', 'return', 'if', 'elif', 'else', 'for', 'while', 'in', 'not', 'and', 'or', 'import', 'from', 'as', 'with', 'try', 'except', 'finally', 'raise', 'yield', 'lambda', 'self', 'None', 'True', 'False', 'async', 'await', 'pass', 'break', 'continue', 'is'],
  js: ['const', 'let', 'var', 'function', 'return', 'if', 'else', 'for', 'while', 'class', 'new', 'import', 'from', 'export', 'default', 'async', 'await', 'try', 'catch', 'throw', 'typeof', 'null', 'true', 'false', 'undefined', 'this'],
  ts: ['const', 'let', 'var', 'function', 'return', 'if', 'else', 'for', 'while', 'class', 'interface', 'type', 'import', 'from', 'export', 'default', 'async', 'await', 'try', 'catch', 'throw', 'new', 'as', 'public', 'private', 'readonly', 'null', 'true', 'false', 'undefined', 'this'],
  java: ['public', 'private', 'protected', 'class', 'interface', 'extends', 'implements', 'return', 'if', 'else', 'for', 'while', 'new', 'void', 'static', 'final', 'try', 'catch', 'throw', 'import', 'package', 'null', 'true', 'false', 'this'],
  sql: ['SELECT', 'FROM', 'WHERE', 'JOIN', 'LEFT', 'RIGHT', 'INNER', 'ON', 'GROUP', 'BY', 'ORDER', 'LIMIT', 'INSERT', 'INTO', 'VALUES', 'UPDATE', 'SET', 'DELETE', 'CREATE', 'TABLE', 'ALTER', 'AND', 'OR', 'AS', 'DISTINCT', 'COUNT', 'SUM'],
  bash: ['echo', 'cd', 'ls', 'grep', 'find', 'cat', 'sudo', 'export', 'if', 'then', 'fi', 'for', 'do', 'done', 'curl', 'python', 'npm', 'git'],
  json: ['true', 'false', 'null'],
}

function alias(lang: string): string {
  const l = lang.toLowerCase()
  if (['py', 'python3'].includes(l)) return 'python'
  if (['javascript', 'js', 'jsx'].includes(l)) return 'js'
  if (['typescript', 'tsx'].includes(l)) return 'ts'
  if (['shell', 'sh', 'zsh', 'console', 'cmd', 'powershell'].includes(l)) return 'bash'
  return l
}

function highlight(code: string, lang: string): string {
  const safe = escapeHtml(code)
  const l = alias(lang)
  const kws = KEYWORDS[l]
  if (!kws) return safe
  // 先护住字符串和注释，再做关键字着色
  const holds: string[] = []
  const hold = (html: string) => { holds.push(html); return `\u0000H${holds.length - 1}\u0000` }
  let s = safe
    .replace(/(#[^\n]*|\/\/[^\n]*|--[^\n]*)/g, (m) => hold(`<span class="hl-c">${m}</span>`))
    .replace(/("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|`(?:[^`\\]|\\.)*`)/g, (m) => hold(`<span class="hl-s">${m}</span>`))
  const kw = kws.slice().sort((a, b) => b.length - a.length)
    .map((k) => k.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|')
  s = s.replace(new RegExp(`\\b(${kw})\\b`, l === 'sql' ? 'gi' : 'g'), '<span class="hl-k">$1</span>')
  s = s.replace(/\b(\d+(?:\.\d+)?)\b/g, '<span class="hl-n">$1</span>')
  return s.replace(/\u0000H(\d+)\u0000/g, (_m, i) => holds[Number(i)])
}

/* ---------- 代码块（带语言标签与复制） ---------- */

function CodeBlock({ code, lang }: { code: string; lang: string }) {
  const [copied, setCopied] = useState(false)
  const html = useMemo(() => highlight(code, lang), [code, lang])
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(code)
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    } catch { /* 忽略：无剪贴板权限 */ }
  }
  return (
    <div className="md-code-block">
      <div className="md-code-head">
        <span className="md-code-lang">{lang || 'text'}</span>
        <button className="md-code-copy" onClick={() => void copy()} title="复制代码">
          {copied ? '✓ 已复制' : '复制'}
        </button>
      </div>
      <pre><code dangerouslySetInnerHTML={{ __html: html }} /></pre>
    </div>
  )
}

/* ---------- 块级解析 ---------- */

type Block =
  | { t: 'heading'; level: number; text: string }
  | { t: 'code'; lang: string; code: string }
  | { t: 'quote'; lines: string[] }
  | { t: 'list'; ordered: boolean; items: Array<{ text: string; checked?: boolean; depth: number }> }
  | { t: 'table'; head: string[]; rows: string[][] }
  | { t: 'hr' }
  | { t: 'p'; lines: string[] }

function parseBlocks(src: string): Block[] {
  const lines = src.replace(/\r\n/g, '\n').split('\n')
  const blocks: Block[] = []
  let i = 0
  const isListLine = (s: string) => /^\s*(?:[-*+]|\d+[.)])\s+/.test(s)
  const isTableSep = (s: string) => /^\s*\|?[\s:-]*-[\s|:-]*\|?\s*$/.test(s) && s.includes('-')

  while (i < lines.length) {
    const line = lines[i]

    // 代码块（容忍未闭合）
    const fence = line.match(/^\s*```\s*([\w+-]*)\s*$/)
    if (fence) {
      const lang = fence[1] || ''
      const buf: string[] = []
      i++
      while (i < lines.length && !/^\s*```\s*$/.test(lines[i])) { buf.push(lines[i]); i++ }
      if (i < lines.length) i++ // 跳过闭合 ```
      blocks.push({ t: 'code', lang, code: buf.join('\n') })
      continue
    }

    // 标题（限 6 级，要求 # 后有空格）
    const h = line.match(/^(#{1,6})\s+(.+)$/)
    if (h) {
      blocks.push({ t: 'heading', level: h[1].length, text: h[2].trim() })
      i++; continue
    }

    // 分割线
    if (/^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/.test(line)) {
      blocks.push({ t: 'hr' }); i++; continue
    }

    // 引用
    if (/^\s*>\s?/.test(line)) {
      const q: string[] = []
      while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
        q.push(lines[i].replace(/^\s*>\s?/, '')); i++
      }
      blocks.push({ t: 'quote', lines: q })
      continue
    }

    // 表格：表头 + 分隔行 + 数据行
    if (line.includes('|') && i + 1 < lines.length && isTableSep(lines[i + 1])) {
      const split = (s: string) => s.trim().replace(/^\||\|$/g, '').split('|').map((c) => c.trim())
      const head = split(line)
      i += 2
      const rows: string[][] = []
      while (i < lines.length && lines[i].includes('|') && lines[i].trim()) {
        rows.push(split(lines[i])); i++
      }
      blocks.push({ t: 'table', head, rows })
      continue
    }

    // 列表（含嵌套与任务项）
    if (isListLine(line)) {
      const items: Array<{ text: string; checked?: boolean; depth: number }> = []
      const first = line.match(/^(\s*)([-*+]|\d+[.)])\s+(.+)$/)!
      const ordered = /\d/.test(first[2])
      while (i < lines.length) {
        const m = lines[i].match(/^(\s*)([-*+]|\d+[.)])\s+(.+)$/)
        if (!m) {
          // 续行（缩进的普通行）并入上一条
          if (items.length && /^\s{2,}\S/.test(lines[i]) && !isListLine(lines[i])) {
            items[items.length - 1].text += ' ' + lines[i].trim(); i++; continue
          }
          break
        }
        let text = m[3]
        let checked: boolean | undefined
        const task = text.match(/^\[([ xX])\]\s*(.*)$/)
        if (task) { checked = task[1].toLowerCase() === 'x'; text = task[2] }
        items.push({ text, checked, depth: Math.floor(m[1].length / 2) })
        i++
      }
      blocks.push({ t: 'list', ordered, items })
      continue
    }

    // 普通段落
    const para: string[] = []
    while (i < lines.length && lines[i].trim() && !/^(#{1,6}\s|```|\s*>|\s*(?:[-*+]|\d+[.)])\s)/.test(lines[i])
      && !(lines[i].includes('|') && i + 1 < lines.length && isTableSep(lines[i + 1]))) {
      para.push(lines[i]); i++
    }
    if (!para.length) { i++; continue } // 跳过空行
    blocks.push({ t: 'p', lines: para })
  }
  return blocks
}

/* ---------- 渲染 ---------- */

function inline(html: string, key?: string | number): ReactNode {
  return <span key={key} dangerouslySetInnerHTML={{ __html: inlineTokens(html) }} />
}

export default function Markdown({ content }: { content: string }) {
  const blocks = useMemo(() => parseBlocks(content || ''), [content])
  if (!content) return null

  return (
    <div className="md-body">
      {blocks.map((b, idx) => {
        switch (b.t) {
          case 'heading': {
            const level = Math.min(6, Math.max(1, b.level))
            const cls = `md-h md-h${level}`
            if (level === 1) return <h1 key={idx} className={cls}>{inline(b.text)}</h1>
            if (level === 2) return <h2 key={idx} className={cls}>{inline(b.text)}</h2>
            if (level === 3) return <h3 key={idx} className={cls}>{inline(b.text)}</h3>
            if (level === 4) return <h4 key={idx} className={cls}>{inline(b.text)}</h4>
            if (level === 5) return <h5 key={idx} className={cls}>{inline(b.text)}</h5>
            return <h6 key={idx} className={cls}>{inline(b.text)}</h6>
          }
          case 'code':
            return <CodeBlock key={idx} code={b.code} lang={b.lang} />
          case 'quote':
            return <blockquote key={idx} className="md-quote">{b.lines.map((l, j) => <div key={j}>{inline(l)}</div>)}</blockquote>
          case 'hr':
            return <hr key={idx} className="md-hr" />
          case 'table':
            return (
              <div className="md-table-wrap" key={idx}>
                <table className="md-table">
                  <thead><tr>{b.head.map((c, j) => <th key={j}>{inline(c)}</th>)}</tr></thead>
                  <tbody>{b.rows.map((r, j) => (
                    <tr key={j}>{r.map((c, k) => <td key={k}>{inline(c)}</td>)}</tr>
                  ))}</tbody>
                </table>
              </div>
            )
          case 'list': {
            const items = b.items.map((it, j) => (
              <li key={j} style={it.depth ? { marginLeft: it.depth * 16 } : undefined}>
                {it.checked !== undefined && (
                  <span className={`md-task ${it.checked ? 'done' : ''}`}>{it.checked ? '✓' : ''}</span>
                )}
                {inline(it.text)}
              </li>
            ))
            return b.ordered
              ? <ol key={idx} className="md-list">{items}</ol>
              : <ul key={idx} className="md-list">{items}</ul>
          }
          case 'p':
          default:
            return <p key={idx} className="md-p">{b.lines.map((l, j) => (
              <span key={j}>{j > 0 && <br />}{inline(l)}</span>
            ))}</p>
        }
      })}
    </div>
  )
}
