import { CircleHelp } from "lucide-react";
import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { useT } from "../i18n";
import "./SettingsHint.css";

/** Help is also used inside labels. Keep the label's one form control intact
 * and cancel label activation, including clicks on the tooltip portal. */
export function SettingsHint({ label, children }: { label: string; children?: ReactNode }) {
  const t = useT();
  const id = useId();
  const trigger = useRef<HTMLSpanElement>(null);
  const bubble = useRef<HTMLSpanElement>(null);
  const leave = useRef(0);
  const [open, setOpen] = useState(false);
  const visible = open && Boolean(children);

  const show = () => {
    window.clearTimeout(leave.current);
    setOpen(true);
  };
  const hide = () => {
    window.clearTimeout(leave.current);
    setOpen(false);
  };
  const leaveSoon = () => {
    window.clearTimeout(leave.current);
    leave.current = window.setTimeout(() => setOpen(false), 140);
  };

  useLayoutEffect(() => {
    if (!visible) return;
    const button = trigger.current;
    const tip = bubble.current;
    if (!button || !tip) return;
    tip.style.maxHeight = "";
    const rect = button.getBoundingClientRect();
    // Prefer the empty side of a wide row so the following labels stay readable.
    const sideways = rect.right + tip.offsetWidth + 18 <= window.innerWidth
      && tip.offsetHeight + 20 <= window.innerHeight;
    if (sideways) {
      const middle = rect.top + (rect.height - tip.offsetHeight) / 2;
      tip.style.left = (rect.right + 6) + "px";
      tip.style.top = Math.max(10, Math.min(middle, window.innerHeight - tip.offsetHeight - 10)) + "px";
      return;
    }
    const below = window.innerHeight - rect.bottom;
    const above = rect.top;
    const up = below < tip.offsetHeight + 18 && above > below;
    tip.style.maxHeight = Math.max(40, (up ? above : below) - 18) + "px";
    const left = Math.min(window.innerWidth - tip.offsetWidth - 10, rect.left + rect.width / 2 - tip.offsetWidth / 2);
    tip.style.left = Math.max(10, left) + "px";
    tip.style.top = (up ? rect.top - tip.offsetHeight - 6 : rect.bottom + 6) + "px";
  }, [visible, children]);

  useEffect(() => {
    if (!visible) return;
    const closeOutside = (event: Event) => {
      if (event.target instanceof Node && (trigger.current?.contains(event.target) || bubble.current?.contains(event.target))) return;
      hide();
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      event.stopPropagation();
      hide();
    };
    window.addEventListener("keydown", onKey, true);
    window.addEventListener("pointerdown", closeOutside, true);
    window.addEventListener("scroll", closeOutside, true);
    window.addEventListener("resize", hide);
    return () => {
      window.clearTimeout(leave.current);
      window.removeEventListener("keydown", onKey, true);
      window.removeEventListener("pointerdown", closeOutside, true);
      window.removeEventListener("scroll", closeOutside, true);
      window.removeEventListener("resize", hide);
    };
  }, [visible]);

  if (!children) return null;
  return <span
    ref={trigger}
    role="button"
    tabIndex={0}
    className="settings-hint"
    aria-label={t("set.help.aria", { label })}
    aria-describedby={visible ? id : undefined}
    onFocus={show}
    onBlur={hide}
    onMouseEnter={show}
    onMouseLeave={leaveSoon}
    onMouseDown={event => event.preventDefault()}
    onClickCapture={event => {
      event.preventDefault();
      event.stopPropagation();
      show();
    }}
    onKeyDown={event => {
      if (event.key !== "Enter" && event.key !== " ") return;
      event.preventDefault();
      event.stopPropagation();
      show();
    }}
  >
    <CircleHelp size={15} aria-hidden="true" />
    {visible && createPortal(
      <span ref={bubble} id={id} className="settings-hint-bubble" role="tooltip">{children}</span>,
      document.body,
    )}
  </span>;
}
