import { Component, type ErrorInfo, type ReactNode } from "react";
import { tNow } from "../i18n";

type ErrorBoundaryProps = { children: ReactNode };
type ErrorBoundaryState = { error: Error | null };

// 路由级渲染错误边界: 任一页面渲染期抛错时兜底为可恢复的错误卡, 而不是
// 卸载整棵 React 树白屏(SPA 无服务端兜底, 审计 FE-01)。仅捕获渲染期异常;
// 网络错误由 TanStack Query 的 error 态处理, 不会进入这里。
export class ErrorBoundary extends Component<ErrorBoundaryProps, ErrorBoundaryState> {
  state: ErrorBoundaryState = { error: null };

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error("render error caught by ErrorBoundary:", error, info.componentStack);
  }

  private reset = (): void => {
    this.setState({ error: null });
  };

  render(): ReactNode {
    const { error } = this.state;
    if (!error) return this.props.children;
    return (
      <div className="boot-error" role="alert">
        <h1>{tNow("set.errb.title")}</h1>
        <p>{error.message || String(error)}</p>
        <div style={{ display: "flex", gap: 12, justifyContent: "center" }}>
          <button onClick={this.reset}>{tNow("set.errb.retry")}</button>
          <a href="/library">{tNow("set.errb.backToLibrary")}</a>
        </div>
      </div>
    );
  }
}
