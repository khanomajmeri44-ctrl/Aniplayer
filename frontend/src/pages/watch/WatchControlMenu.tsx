import type { ReactNode } from "react";
import type { MenuName } from "./useWatchPlayerInteractions";

export function WatchControlMenu({
  name,
  label,
  icon,
  open,
  onOpen,
  onClose,
  children,
  wide = false,
}: {
  name: MenuName;
  label: string;
  icon: ReactNode;
  open: boolean;
  onOpen: (name: MenuName) => void;
  onClose: () => void;
  children: ReactNode;
  wide?: boolean;
}) {
  return (
    <div
      className={`control-menu ${open ? "open" : ""}`}
      onMouseEnter={() => {
        if (window.matchMedia("(hover:hover) and (pointer:fine) and (min-width:761px)").matches) onOpen(name);
      }}
      onMouseLeave={() => {
        if (window.matchMedia("(hover:hover) and (pointer:fine) and (min-width:761px)").matches) onClose();
      }}
      onBlurCapture={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget)) onClose();
      }}
    >
      <button
        type="button"
        className={`control-menu-trigger ${open ? "active" : ""}`}
        aria-label={label}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => (open ? onClose() : onOpen(name))}
      >
        {icon}
      </button>
      <div className={`control-popover ${wide ? "wide" : ""}`} role="menu" aria-label={label}>
        {children}
      </div>
    </div>
  );
}
