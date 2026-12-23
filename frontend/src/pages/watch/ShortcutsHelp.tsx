import { Modal } from "../../components/Ui";
import { useT } from "../../i18n";
import type { WatchMessageKey } from "../../i18n/messages/zh-Hans/watch";

/** 快捷键说明 (2026-11-04)。清单逐一核对自
 * frontend/src/pages/watch/useWatchPlayerInteractions.ts 的 onKeyDown
 * (332-406) 与 lib/playerShortcuts.ts 常量, 禁止编造。 */
const SHORTCUTS: { keys?: string; keysKey?: WatchMessageKey; actionKey: WatchMessageKey }[] = [
  { keys: "Space", actionKey: "watch.shortcuts.actPlay" },
  { keys: "F", actionKey: "watch.shortcuts.actFullscreen" },
  { keys: "D", actionKey: "watch.shortcuts.actDanmaku" },
  { keys: "M", actionKey: "watch.shortcuts.actMute" },
  { keys: "←", actionKey: "watch.shortcuts.actRewind" },
  { keys: "→", actionKey: "watch.shortcuts.actForward" },
  { keysKey: "watch.shortcuts.holdKey", actionKey: "watch.shortcuts.actHoldForward" },
  { keys: "↑ / ↓", actionKey: "watch.shortcuts.actVolume" },
];

export function ShortcutsHelp({ onClose }: { onClose: () => void }) {
  const t = useT();
  return <Modal title={t("watch.shortcuts.title")} onClose={onClose}>
    <div className="fx-panel">
      <div className="shortcut-list">
        {SHORTCUTS.map((item) => <div className="shortcut-row" key={item.keys ?? item.keysKey}>
          <span>{t(item.actionKey)}</span><kbd>{item.keysKey ? t(item.keysKey) : item.keys}</kbd>
        </div>)}
      </div>
      <p className="fx-note">{t("watch.shortcuts.note")}</p>
      <div className="sheet-actions"><button type="button" className="glass-button primary" onClick={onClose}>{t("watch.shortcuts.ok")}</button></div>
    </div>
  </Modal>;
}
