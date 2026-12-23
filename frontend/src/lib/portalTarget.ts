import { useEffect, useState } from "react";

function currentPortalTarget(): HTMLElement {
  // 全屏模式下 body 下非全屏子树不渲染——portal 必须挂到全屏元素内,
  // 否则播放器浮层(右键菜单/弹窗)在全屏时不可见(2026-11-04 用户报障)。
  const fullscreen = typeof document !== "undefined" ? document.fullscreenElement : null;
  return fullscreen instanceof HTMLElement && fullscreen.isConnected ? fullscreen : document.body;
}

/** 全屏感知的 portal 挂载点: 非 fullsceen 时为 body, 全屏时跟随全屏元素;
 * fullscreenchange 时重渲染使 React 把已挂 portal 子树搬到新容器。 */
export function usePortalTarget(): HTMLElement {
  const [target, setTarget] = useState<HTMLElement>(() => currentPortalTarget());
  useEffect(() => {
    const sync = () => setTarget(currentPortalTarget());
    sync();
    document.addEventListener("fullscreenchange", sync);
    return () => document.removeEventListener("fullscreenchange", sync);
  }, []);
  return target;
}
