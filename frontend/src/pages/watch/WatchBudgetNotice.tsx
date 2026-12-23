import { useRef } from "react";
import { useT } from "../../i18n";
import type { PlaybackMode } from "../../lib/playbackPolicy";
import type { MeasuredBudgetNoticeKind } from "./measuredBudgetNotice";
import "./WatchBudgetNotice.css";

export type BudgetNoticeProps = { limited: boolean; mode: PlaybackMode; requested: boolean;
  noticeKind?: MeasuredBudgetNoticeKind | null;
  error?: boolean; menuOpen?: boolean; catchingUp?: boolean; autoplayBlocked?: boolean; connectionNotice?: string | null; roomWaiting?: string | null;
  onDataSaver(): void; onContinue(): void };

/** Non-modal advice. Playback and mode transitions stay with the existing owner. */
export function WatchBudgetNotice(props: BudgetNoticeProps) {
  const t = useT();
  const previousFocus = useRef<HTMLElement | null>(null);
  if (!props.limited || !props.requested || props.mode !== "auto" || props.error || props.catchingUp
    || props.menuOpen || props.autoplayBlocked || props.connectionNotice || props.roomWaiting) return null;
  const restoreFocus = () => { if (previousFocus.current?.isConnected) previousFocus.current.focus(); };
  const keepAutomatic = () => { props.onContinue(); restoreFocus(); };
  return <section className="watch-budget-notice" role="status" aria-live="polite" aria-label={t("watch.budget.aria")}
    onFocusCapture={event => {
      if (event.relatedTarget instanceof HTMLElement && !event.currentTarget.contains(event.relatedTarget)) {
        previousFocus.current = event.relatedTarget;
      }
    }}
    onClick={event => event.stopPropagation()} onDoubleClick={event => event.stopPropagation()}
    onPointerDown={event => event.stopPropagation()} onPointerMove={event => event.stopPropagation()} onPointerUp={event => event.stopPropagation()}
    onKeyDown={event => {
      if (event.key !== "Tab") event.stopPropagation();
      if (event.key === "Escape") { event.preventDefault(); keepAutomatic(); }
    }}>
    <strong>{props.noticeKind === "minimum-unsustainable" ? t("watch.budget.minimumUnsustainable")
      : props.noticeKind === "hd-shortfall-presented" ? t("watch.budget.hdShortfall") : t("watch.budget.slowNetwork")}</strong>
    <p>{props.noticeKind === "minimum-unsustainable" ? t("watch.budget.minimumNote")
      : props.noticeKind === "hd-shortfall-presented" ? t("watch.budget.hdBackNote")
        : t("watch.budget.adjustNote")}</p>
    <div className="watch-budget-actions">
      <button type="button" onClick={() => { props.onDataSaver(); restoreFocus(); }}>{t("watch.budget.dataSaver")}</button>
      <button type="button" onClick={keepAutomatic}>{t("watch.budget.continueAuto")}</button>
    </div>
  </section>;
}
