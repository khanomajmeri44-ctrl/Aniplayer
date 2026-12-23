import { createPortal } from "react-dom";
import type { ButtonHTMLAttributes, PropsWithChildren, ReactNode } from "react";
import { X } from "lucide-react";
import { useT } from "../i18n";
import { usePortalTarget } from "../lib/portalTarget";

export function GlassButton({ className = "", ...props }: ButtonHTMLAttributes<HTMLButtonElement>) {
  return <button className={`glass-button ${className}`} {...props} />;
}

export function IconButton({ label, children, className = "", ...props }: PropsWithChildren<{ label: string; className?: string } & ButtonHTMLAttributes<HTMLButtonElement>>) {
  return (
    <button className={`icon-button ${className}`} aria-label={label} title={label} {...props}>
      {children}
    </button>
  );
}

export function Skeleton({ lines = 3 }: { lines?: number }) {
  const t = useT();
  return (
    <div className="skeleton-stack" aria-label={t("set.ui.loadingAria")}>
      {Array.from({ length: lines }).map((_, index) => <i key={index} />)}
    </div>
  );
}

export function EmptyState({ title, body, action }: { title: string; body: string; action?: ReactNode }) {
  return (
    <div className="empty-state">
      <img className="empty-illustration" src="/static/liquid-glass-empty-state.png" alt="" width={144} height={144} loading="lazy" decoding="async" onError={(event) => { event.currentTarget.hidden = true; }} />
      <h2>{title}</h2>
      <p>{body}</p>
      {action}
    </div>
  );
}

export function Modal({ title, onClose, children, wide = false, closeDisabled = false, className = "" }: PropsWithChildren<{ title: string; onClose: () => void; wide?: boolean; closeDisabled?: boolean; className?: string }>) {
  // 挂到 portal 挂载点：非全屏时为 document.body——glass 材质祖先
  // （settings-content 等）的 backdrop-filter 会为 position:fixed 后代创建
  // containing block，弹窗会被困在该面板内部只覆盖局部；portal 后弹窗始终
  // 覆盖全视口。全屏时挂载点跟随全屏元素（body 下非全屏子树不渲染，否则
  // 播放器全屏时所有弹窗不可见，2026-11-04 用户报障）。嵌套弹窗按渲染顺序
  // 成为兄弟节点，后者自然在上层。
  const t = useT();
  const portalTarget = usePortalTarget();
  return createPortal(
    <div className="modal-backdrop" role="presentation" onMouseDown={(event) => event.target === event.currentTarget && !closeDisabled && onClose()}>
      <section className={`glass-modal ${wide ? "wide" : ""} ${className}`} role="dialog" aria-modal="true" aria-label={title}>
        <header className="modal-head">
          <h2>{title}</h2>
          <IconButton label={closeDisabled ? t("set.ui.closeDisabledHint") : t("set.ui.close")} disabled={closeDisabled} onClick={onClose}><X size={20} /></IconButton>
        </header>
        <div className="modal-body">{children}</div>
      </section>
    </div>,
    portalTarget,
  );
}

export function ProgressBar({ value, label }: { value: number; label?: string }) {
  const safe = Math.max(0, Math.min(1, Number.isFinite(value) ? value : 0));
  return (
    <div className="progress-wrap" aria-label={label || `${Math.round(safe * 100)}%`}>
      <div className="progress-track"><i style={{ width: `${safe * 100}%` }} /></div>
      {label && <span>{label}</span>}
    </div>
  );
}
