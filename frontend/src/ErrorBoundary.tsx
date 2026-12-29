import { Component, type ErrorInfo, type ReactNode } from 'react';

interface Props {
  children: ReactNode;
  scope?: 'root' | 'page';
  resetKey?: string | number;
  onReset?: () => void;
}

interface State {
  hasError: boolean;
  error: Error | null;
}

function isChunkLoadError(err: Error | null): boolean {
  if (!err) return false;
  const msg = `${err.name} ${err.message}`.toLowerCase();
  return (
    msg.includes('dynamically imported module') ||
    msg.includes('loading chunk') ||
    msg.includes('chunkloaderror') ||
    msg.includes('failed to fetch dynamically imported') ||
    msg.includes('importing a module script failed')
  );
}

export default class ErrorBoundary extends Component<Props, State> {
  state: State = { hasError: false, error: null };

  static getDerivedStateFromError(error: Error): State {
    return { hasError: true, error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error('[ErrorBoundary]', this.props.scope || 'page', error, info.componentStack);
  }

  componentDidUpdate(prevProps: Props) {
    if (this.state.hasError && prevProps.resetKey !== this.props.resetKey) {
      this.setState({ hasError: false, error: null });
    }
  }

  private handleRetry = () => {
    if (isChunkLoadError(this.state.error)) {
      window.location.reload();
      return;
    }
    this.setState({ hasError: false, error: null });
    this.props.onReset?.();
  };

  render() {
    if (!this.state.hasError) {
      return this.props.children;
    }
    const chunkErr = isChunkLoadError(this.state.error);
    const isRoot = this.props.scope === 'root';
    return (
      <div
        role="alert"
        style={{
          minHeight: isRoot ? '100dvh' : '50vh',
          display: 'grid',
          placeItems: 'center',
          padding: '32px 20px',
          background: isRoot ? '#f7f8fa' : 'transparent',
          color: '#1d2129',
        }}
      >
        <div
          style={{
            maxWidth: 440,
            width: '100%',
            background: '#ffffff',
            border: '1px solid #e5e6eb',
            borderRadius: 12,
            padding: '24px 24px 20px',
            boxShadow: '0 8px 24px rgba(29, 33, 41, 0.08)',
            display: 'grid',
            gap: 12,
          }}
        >
          <div style={{ fontSize: 16, fontWeight: 600 }}>
            {chunkErr ? '页面版本已更新，需要刷新' : '当前模块渲染遇到意外异常'}
          </div>
          <p style={{ margin: 0, fontSize: 13.5, lineHeight: 1.6, color: '#4e5969' }}>
            {chunkErr
              ? '站点刚刚发布了新版本，当前标签页引用的静态脚本已过期。刷新页面即可恢复最新界面。'
              : '已阻止异常扩散至整站，你可以先重试加载当前模块，或刷新页面恢复。'}
          </p>
          {!chunkErr && this.state.error?.message && (
            <code
              style={{
                fontSize: 12,
                color: '#86909c',
                background: '#f7f8fa',
                padding: '8px 10px',
                borderRadius: 6,
                wordBreak: 'break-word',
              }}
            >
              {this.state.error.message}
            </code>
          )}
          <div style={{ display: 'flex', gap: 10, justifyContent: 'flex-end', marginTop: 4 }}>
            {!chunkErr && (
              <button
                type="button"
                onClick={this.handleRetry}
                style={{
                  padding: '7px 14px',
                  borderRadius: 8,
                  border: '1px solid #d9dce3',
                  background: '#ffffff',
                  color: '#1d2129',
                  fontSize: 13,
                  cursor: 'pointer',
                }}
              >
                重试当前模块
              </button>
            )}
            <button
              type="button"
              onClick={() => window.location.reload()}
              style={{
                padding: '7px 16px',
                borderRadius: 8,
                border: 'none',
                background: '#165dff',
                color: '#ffffff',
                fontSize: 13,
                fontWeight: 500,
                cursor: 'pointer',
              }}
            >
              刷新页面
            </button>
          </div>
        </div>
      </div>
    );
  }
}
