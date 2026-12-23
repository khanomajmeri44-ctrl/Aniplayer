import { useEffect, useRef, type ReactNode } from "react";
import { Send } from "lucide-react";
import { useT } from "../../i18n";
import type { DanmuComposer, DanmuMode } from "./useWatchDanmuSend";

/** 弹弹play标准色。 */
export const DANMU_COLORS = [
  { value: 0xffffff, labelKey: "watch.sendbar.colorWhite" },
  { value: 0xfe0302, labelKey: "watch.sendbar.colorRed" },
  { value: 0xff7204, labelKey: "watch.sendbar.colorOrange" },
  { value: 0xffaa02, labelKey: "watch.sendbar.colorYellow" },
  { value: 0x01cd5e, labelKey: "watch.sendbar.colorGreen" },
  { value: 0x00ffff, labelKey: "watch.sendbar.colorCyan" },
  { value: 0x00b7ff, labelKey: "watch.sendbar.colorBlue" },
  { value: 0xff8bb2, labelKey: "watch.sendbar.colorPink" },
] as const;

const DANMU_MODES: Array<{ value: DanmuMode; labelKey: "watch.sendbar.modeScroll" | "watch.sendbar.modeTop" | "watch.sendbar.modeBottom" }> = [
  { value: 0, labelKey: "watch.sendbar.modeScroll" },
  { value: 1, labelKey: "watch.sendbar.modeTop" },
  { value: 2, labelKey: "watch.sendbar.modeBottom" },
];

export function DanmuStyles({ composer: { draft, change } }: { composer: DanmuComposer }) {
  const t = useT();
  return <div className="danmu-send-options">
    <span>{t("watch.sendbar.position")}</span>
    <div className="danmu-send-modes" role="radiogroup" aria-label={t("watch.sendbar.modeAria")}>
      {DANMU_MODES.map(({ value, labelKey }) => <button key={value} type="button" role="radio" aria-label={t(labelKey)}
        aria-checked={draft.mode === value} onClick={() => change({ mode: value })}>{t(labelKey)}</button>)}
    </div>
    <span>{t("watch.sendbar.color")}</span>
    <div className="danmu-send-colors" role="radiogroup" aria-label={t("watch.sendbar.colorAria")}>
      {DANMU_COLORS.map(({ value, labelKey }) => <button key={value} type="button" role="radio" aria-label={t(labelKey)}
        aria-checked={draft.color === value} title={t(labelKey)} onClick={() => change({ color: value })}>
        <i style={{ background: `#${value.toString(16).padStart(6, "0")}` }} />
      </button>)}
    </div>
  </div>;
}

export default function DanmuSendBar({
  composer: { draft, loggedIn, checkingLogin, change, send }, onLogin, styleButton, focus = false,
}: { composer: DanmuComposer; onLogin: () => void; styleButton?: ReactNode; focus?: boolean }) {
  const t = useT();
  const input = useRef<HTMLInputElement>(null);
  const sending = draft.status === "sending";
  useEffect(() => { if (focus && loggedIn) input.current?.focus(); }, [focus, loggedIn]);

  if (checkingLogin) return <span className="danmu-login-entry" role="status">{t("watch.sendbar.checkingLogin")}</span>;
  if (!loggedIn) return <button type="button" className="danmu-login-entry" onClick={onLogin}>{t("watch.sendbar.loginPrompt")}</button>;

  return <form className="danmu-send" onSubmit={event => {
    event.preventDefault();
    if (loggedIn && !sending && draft.text.trim()) void send();
  }}>
    <div className="danmu-send-row">
      {styleButton}
      <input ref={input} className="danmu-send-input" value={draft.text} maxLength={100}
        placeholder={t("watch.sendbar.placeholder")} aria-label={t("watch.sendbar.contentAria")}
        disabled={sending} autoComplete="off"
        onChange={event => change({ text: event.target.value, note: "", status: "idle" })}
        onKeyDown={event => {
          if (event.key === "Enter" && (event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229)) event.preventDefault();
        }} />
      <button type="submit" className="danmu-send-button" disabled={sending || !draft.text.trim()}>
        <Send size={15} />{sending ? t("watch.sendbar.sending") : t("watch.sendbar.send")}
      </button>
    </div>
    {draft.note && <p className={`danmu-send-note ${draft.status}`} role="status">{draft.note}</p>}
  </form>;
}
