import { Component, Suspense, type ReactNode } from 'react'
import { RefreshCw } from 'lucide-react'
import { Busy } from './ui'

// Each boundary only surrounds the deferred content. The page shell and
// native modal keep their focus, navigation and close controls on failure.
export class Feature extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false }
  static getDerivedStateFromError() {
    return { failed: true }
  }
  render() {
    if (this.state.failed)
      return (
        <div role="alert" className="feature-recovery">
          <p>此功能未能加载，请检查网络后重新加载页面。</p>
          <small>将保留当前页面地址。重新加载会清除未保存的输入。</small>
          <button type="button" className="btn" onClick={() => window.location.reload()}>
            <RefreshCw size={15} />
            重新加载
          </button>
        </div>
      )
    return <Suspense fallback={<Busy label="正在加载功能" />}>{this.props.children}</Suspense>
  }
}
