import { type ReactElement, useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { CloudDownload, Info, Link2, ListPlus, Magnet, Upload } from "lucide-react";
import { usePortalTarget } from "../../lib/portalTarget";
import { useT, tNow, type TranslateFn } from "../../i18n";
import "./EpisodeContextMenu.css";

export type EpisodeContextMenuAction =
  | "details"
  | "append-source"
  | "cloud-replace"
  | "local-replace"
  | "copy-play-link"
  | "copy-magnet";

export interface EpisodeContextMenuCapabilities {
  canReplaceSource: boolean;
  canAppendSources: boolean;
  canUploadSubmit: boolean;
  playable: boolean;
  hasMagnet: boolean;
}

export interface EpisodeContextMenuItem {
  action: EpisodeContextMenuAction;
  label: string;
  hint: string;
  icon: ReactElement;
  disabled: boolean;
}

/** 菜单项与后端门禁一一对应: 云端换源/追加源=download.replace,
 * 追加源另需 subscription.duplicate, 本地换源=upload.submit。
 * t 缺省为 tNow(调用时取值), 组件渲染路径传入 useT() 以订阅语言切换。 */
export function episodeContextMenuItems(capabilities: EpisodeContextMenuCapabilities, t: TranslateFn = tNow): EpisodeContextMenuItem[] {
  const canAppend = capabilities.canReplaceSource && capabilities.canAppendSources;
  const permissionHint = t("detail.menu.noPermission");
  return [
    { action: "details", label: t("detail.menu.details"), hint: t("detail.menu.detailsHint"), icon: <Info size={17} />, disabled: false },
    { action: "append-source", label: t("detail.menu.appendSource"), hint: canAppend ? t("detail.menu.appendSourceHint") : permissionHint, icon: <ListPlus size={17} />, disabled: !canAppend },
    { action: "cloud-replace", label: t("detail.menu.cloudReplace"), hint: capabilities.canReplaceSource ? t("detail.menu.cloudReplaceHint") : permissionHint, icon: <CloudDownload size={17} />, disabled: !capabilities.canReplaceSource },
    { action: "local-replace", label: t("detail.menu.localReplace"), hint: capabilities.canUploadSubmit ? t("detail.menu.localReplaceHint") : permissionHint, icon: <Upload size={17} />, disabled: !capabilities.canUploadSubmit },
    { action: "copy-play-link", label: t("detail.menu.copyPlayLink"), hint: capabilities.playable ? t("detail.menu.copyPlayLinkHint") : t("detail.menu.playLinkUnavailable"), icon: <Link2 size={17} />, disabled: !capabilities.playable },
    { action: "copy-magnet", label: t("detail.menu.copyMagnet"), hint: capabilities.hasMagnet ? t("detail.menu.copyMagnetHint") : t("detail.menu.noMagnetSource"), icon: <Magnet size={17} />, disabled: !capabilities.hasMagnet },
  ];
}

export interface EpisodeContextMenuProps {
  anchor: { x: number; y: number };
  capabilities: EpisodeContextMenuCapabilities;
  onAction: (action: EpisodeContextMenuAction) => void;
  onClose: () => void;
}

/** 剧集卡片右键菜单。Esc/点击外部/滚动/失焦关闭; 位置在视口内钳制;
 * 视觉与播放器右键菜单一致的深色磨砂玻璃(恒深底浅字, 不随主题反转)。 */
export function EpisodeContextMenu({ anchor, capabilities, onAction, onClose }: EpisodeContextMenuProps) {
  const t = useT();
  const ref = useRef<HTMLDivElement>(null);
  const portalTarget = usePortalTarget();
  const [position, setPosition] = useState<{ left: number; top: number } | null>(null);
  const items = episodeContextMenuItems(capabilities, t);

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
    <div ref={ref} className="episode-context-menu" role="menu" aria-label={t("detail.menu.ariaLabel")}
      style={{ left: position?.left ?? anchor.x, top: position?.top ?? anchor.y, visibility: position ? "visible" : "hidden" }}>
      {items.map((item) => <button key={item.action} type="button" role="menuitem" disabled={item.disabled}
        onClick={() => { if (item.disabled) return; onClose(); onAction(item.action); }}>
        {item.icon}<span><b>{item.label}</b><small>{item.hint}</small></span>
      </button>)}
    </div>,
    portalTarget,
  );
}