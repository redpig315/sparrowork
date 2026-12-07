import { Component, type ErrorInfo, type ReactNode } from 'react'
import { reportUiError } from './api'

interface Props {
  children: ReactNode
}

interface State {
  error: Error | null
  info: string
}

/**
 * 根级错误边界：任何渲染期异常都被拦下并显示可恢复的错误卡片，
 * 避免 WebView 整页白屏（此前任务执行完毕后偶发白屏即此原因）。
 */
export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null, info: '' }

  static getDerivedStateFromError(error: Error): Partial<State> {
    return { error }
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    // 记录组件栈，便于定位是哪个渲染分支崩溃
    const componentStack = info.componentStack || ''
    this.setState({ info: componentStack })
    console.error('[ErrorBoundary]', error, componentStack)
    // 自动上报到引擎（落盘 ui_errors.log），失败静默
    reportUiError({
      message: error?.message || String(error),
      stack: error?.stack || '',
      component_stack: componentStack,
      version: '0.9.3',
    })
  }

  render() {
    if (this.state.error) {
      return (
        <div style={{
          minHeight: '100vh', display: 'flex', alignItems: 'center', justifyContent: 'center',
          background: 'var(--bg, #f5f6f8)', padding: 24,
        }}>
          <div style={{
            maxWidth: 560, width: '100%', background: '#fff', borderRadius: 12, padding: '22px 24px',
            boxShadow: '0 6px 24px rgba(0,0,0,.10)', fontFamily: 'system-ui, sans-serif',
          }}>
            <h2 style={{ margin: '0 0 8px', fontSize: 17 }}>界面渲染出现异常</h2>
            <p style={{ margin: '0 0 12px', color: '#666', fontSize: 13 }}>
              应用已拦截该错误并保持可用。点击下方按钮重载界面即可恢复；若反复出现，请把错误详情反馈给开发。
            </p>
            <pre style={{
              margin: '0 0 14px', padding: 10, background: '#f6f7f9', borderRadius: 8,
              fontSize: 12, maxHeight: 160, overflow: 'auto', whiteSpace: 'pre-wrap', wordBreak: 'break-all',
            }}>{String(this.state.error?.message || this.state.error)}
            {this.state.info ? `\n--- 组件栈 ---${this.state.info}` : ''}</pre>
            <div style={{ display: 'flex', gap: 10 }}>
              <button
                onClick={() => { this.setState({ error: null, info: '' }) }}
                style={{ padding: '7px 16px', borderRadius: 8, border: '1px solid #d0d3d9', background: '#fff', cursor: 'pointer' }}>
                恢复界面
              </button>
              <button
                onClick={() => { window.location.reload() }}
                style={{ padding: '7px 16px', borderRadius: 8, border: 'none', background: '#2563eb', color: '#fff', cursor: 'pointer' }}>
                整页重载
              </button>
            </div>
          </div>
        </div>
      )
    }
    return this.props.children
  }
}
