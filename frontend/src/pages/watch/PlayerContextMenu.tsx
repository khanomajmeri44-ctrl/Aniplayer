import { type ReactElement, useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Activity, History, Keyboard, Link2, Palette, SlidersHorizontal } from "lucide-react";
import { useT } from "../../i18n";
import type { WatchMessageKey } from "../../i18n/messages/zh-Hans/watch";
import { usePortalTarget } from "../../lib/portalTarget";

export type PlayerContextMenuAction =
  | "copy-time-link"
  | "color"
  | "audio"
  | "shortcuts"
  | "history"
  | "stats";

export interface PlayerContextMenuProps {
  anchor: { x: number; y: number };
  onAction: (action: PlayerContextMenuAction) => void;
  onClose: () => void;
  exclude?: PlayerContextMenuAction[];
}

const MENU_ITEMS: { action: PlayerContextMenuAction; labelKey: WatchMessageKey; hintKey: WatchMessageKey; icon: ReactElement }[] = [
  { action: "copy-time-link", labelKey: "watch.ctxmenu.copyTimeLink", hintKey: "watch.ctxmenu.copyTimeLinkHint", icon: <Link2 size={17} /> },
  { action: "color", labelKey: "watch.ctxmenu.color", hintKey: "watch.ctxmenu.colorHint", icon: <Palette size={17} /> },
  { action: "audio", labelKey: "watch.ctxmenu.audio", hintKey: "watch.ctxmenu.audioHint", icon: <SlidersHorizontal size={17} /> },
  { action: "shortcuts", labelKey: "watch.ctxmenu.shortcuts", icon: <Keyboard size={17} />, hintKey: "watch.ctxmenu.shortcutsHint" },
  { action: "history", labelKey: "watch.ctxmenu.history", icon: <History size={17} />, hintKey: "watch.ctxmenu.historyHint" },
  { action: "stats", labelKey: "watch.ctxmenu.stats", icon: <Activity size={17} />, hintKey: "watch.ctxmenu.statsHint" },
];

/** 播放器右键磨砂玻璃菜单 (2026-11-04)。Esc/点击外部/滚动/失焦关闭;
 * 位置在视口内钳制; portal 挂载点全屏感知(挂 body 会被播放器 overflow
 * 裁剪, 全屏时 body 下非全屏子树不渲染——见 usePortalTarget)。 */
export function PlayerContextMenu({ anchor, onAction, onClose, exclude = [] }: PlayerContextMenuProps) {
  const t = useT();
  const ref = useRef<HTMLDivElement>(null);
  const portalTarget = usePortalTarget();
  const [position, setPosition] = useState<{ left: number; top: number } | null>(null);

  useLayoutEffect(() => {
    const element = ref.current;
    if (!element) return;
    const rect = element.getBoundingClientRect();
    const left = Math.max(8, Math.min(anchor.x, window.innerWidth - rect.width - 8));
    const top = Math.max(8, Math.min(anchor.y, window.innerHeight - rect.height - 8));
    setPosition({ left, top });
  }, [anchor.x, anchor.y]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") { event.preventDefault(); onClose(); }
    };
    const onPointerDown = (event: PointerEvent) => {
      if (ref.current && !ref.current.contains(event.target as Node)) onClose();
    };
    const onWheel = () => onClose();
    const onBlur = () => onClose();
    window.addEventListener("keydown", onKeyDown, true);
    window.addEventListener("pointerdown", onPointerDown, true);
    window.addEventListener("wheel", onWheel, { passive: true, capture: true });
    window.addEventListener("blur", onBlur);
    return () => {
      window.removeEventListener("keydown", onKeyDown, true);
      window.removeEventListener("pointerdown", onPointerDown, true);
      window.removeEventListener("wheel", onWheel, true);
      window.removeEventListener("blur", onBlur);
    };
  }, [onClose]);

  return createPortal(
    <div ref={ref} className="player-context-menu" role="menu" aria-label={t("watch.ctxmenu.aria")}
      style={{ left: position?.left ?? anchor.x, top: position?.top ?? anchor.y, visibility: position ? "visible" : "hidden" }}>
      {MENU_ITEMS.filter((item) => !exclude.includes(item.action)).map((item) => <button key={item.action} type="button" role="menuitem"
        onClick={() => { onClose(); onAction(item.action); }}>
        {item.icon}<span><b>{t(item.labelKey)}</b><small>{t(item.hintKey)}</small></span>
      </button>)}
    </div>,
    portalTarget,
  );
}
