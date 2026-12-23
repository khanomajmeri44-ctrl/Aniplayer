import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { MessageSquareOff, MessageSquareText, Send, Settings2, Type } from "lucide-react";
import { useT } from "../../i18n";
import DanmuLoginDialog from "./DanmuLoginDialog";
import DanmuSendBar, { DanmuStyles } from "./DanmuSendBar";
import type { DanmuComposer } from "./useWatchDanmuSend";
import type { MenuName } from "./useWatchPlayerInteractions";
import "./WatchDanmuControls.css";

type Props = {
  fullscreen: boolean;
  enabled: boolean;
  loading: boolean;
  onToggle: () => void;
  openMenu: MenuName | null;
  onOpen: (menu: MenuName | null) => void;
  composer?: DanmuComposer;
  children: ReactNode;
};

export default function WatchDanmuControls({ fullscreen, enabled, loading, onToggle, openMenu, onOpen, composer, children }: Props) {
  const t = useT();
  const root = useRef<HTMLDivElement>(null);
  const id = useId();
  const [accountOpen, setAccountOpen] = useState(false);
  const openAccount = () => setAccountOpen(true);
  const settings = openMenu === "danmaku";
  const styles = !fullscreen && composer?.loggedIn === true && openMenu === "danmu-style";
  const sending = fullscreen && openMenu === "danmu-send";
  const opened = settings || styles || sending;
  useEffect(() => {
    if (!opened) return;
    const dismiss = (event: PointerEvent) => {
      if (event.target instanceof Node && !root.current?.contains(event.target)) onOpen(null);
    };
    document.addEventListener("pointerdown", dismiss);
    return () => document.removeEventListener("pointerdown", dismiss);
  }, [opened, onOpen]);

  const popupButton = (menu: MenuName, label: string, icon: ReactNode, active: boolean) =>
    <button className="watch-danmu-button" type="button" aria-label={label} title={label}
      aria-expanded={active} aria-controls={active ? id : undefined} onClick={() => onOpen(active ? null : menu)}>
      {icon}
    </button>;

  return <div ref={root} className={`watch-danmu-controls ${fullscreen ? "in-fullscreen" : "below-player"}`}
    onContextMenu={event => event.stopPropagation()}
    onBlurCapture={event => {
      if (opened && event.currentTarget.contains(event.target)
        && event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) onOpen(null);
    }}
    onKeyDown={event => {
      if (event.key !== "Escape" || !opened) return;
      event.preventDefault();
      event.stopPropagation();
      root.current?.querySelector<HTMLButtonElement>('[aria-expanded="true"]')?.focus();
      onOpen(null);
    }}>
    {fullscreen && composer && popupButton("danmu-send", t("watch.danmuctl.send"), <Send />, sending)}
    <button type="button" className="watch-danmu-button watch-danmu-switch" aria-label={t("watch.danmuctl.switchAria")}
      title={enabled ? t("watch.danmuctl.turnOff") : t("watch.danmuctl.turnOn")} aria-pressed={enabled} aria-busy={loading} onClick={onToggle}>
      {enabled ? <MessageSquareText /> : <MessageSquareOff />}
    </button>
    {popupButton("danmaku", t("watch.danmuctl.settings"), <Settings2 />, settings)}
    {!fullscreen && composer && <DanmuSendBar composer={composer} onLogin={openAccount}
      styleButton={popupButton("danmu-style", t("watch.danmuctl.styles"), <Type />, styles)} />}
    {settings && <section id={id} className="control-popover watch-danmu-flyout" aria-label={t("watch.danmuctl.settings")}>{children}</section>}
    {styles && composer && <section id={id} className="watch-danmu-flyout" aria-label={t("watch.danmuctl.styles")}>
      <DanmuStyles composer={composer} />
      <button type="button" className="danmu-account-action" onClick={openAccount}>{t("watch.danmuctl.account")}</button>
    </section>}
    {sending && composer && <section id={id} className="watch-danmu-flyout" aria-label={t("watch.danmuctl.send")}>
      <DanmuSendBar composer={composer} onLogin={openAccount} focus />
      {composer.loggedIn && <>
        <DanmuStyles composer={composer} />
        <button type="button" className="danmu-account-action" onClick={openAccount}>{t("watch.danmuctl.account")}</button>
      </>}
    </section>}
    {accountOpen && composer && <DanmuLoginDialog loggedIn={composer.loggedIn}
      updateAccount={async token => {
        await composer.updateAccount(token);
        if (fullscreen && token !== undefined) onOpen("danmu-send");
      }}
      onClose={() => setAccountOpen(false)} />}
  </div>;
}
