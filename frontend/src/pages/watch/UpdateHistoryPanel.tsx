import { useEffect, useState } from "react";
import { GlassButton, Modal } from "../../components/Ui";
import { useT } from "../../i18n";
import type { WatchMessageKey } from "../../i18n/messages/zh-Hans/watch";
import { endpoints } from "../../lib/api";

/** 内置发版说明(来源: 仓库 deploy/app-releases-notes/AniPlayer-{ver}.md,
 * 随前端构建打包; 手动同步最近 5 个版本)。展示时注明数据来源。 */
const BUNDLED_RELEASE_NOTES: { version: string; itemKeys: WatchMessageKey[] }[] = [
  {
    version: "1.19.0",
    itemKeys: ["watch.updhist.note1190a", "watch.updhist.note1190b"],
  },
  {
    version: "1.18.2",
    itemKeys: ["watch.updhist.note1182a", "watch.updhist.note1182b"],
  },
  {
    version: "1.18.1",
    itemKeys: ["watch.updhist.note1181a", "watch.updhist.note1181b"],
  },
  {
    version: "1.18.0",
    itemKeys: ["watch.updhist.note1180a", "watch.updhist.note1180b"],
  },
  {
    version: "1.17.6",
    itemKeys: ["watch.updhist.note1176a"],
  },
];

export function UpdateHistoryPanel({ onClose }: { onClose: () => void }) {
  const t = useT();
  const [channel, setChannel] = useState<{ version: string; notes: string } | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let alive = true;
    endpoints.appLatest()
      .then((payload) => {
        if (!alive) return;
        const latest = payload.latest;
        if (latest) setChannel({ version: latest.version, notes: latest.notes || "" });
      })
      .catch(() => { if (alive) setFailed(true); });
    return () => { alive = false; };
  }, []);

  return <Modal title={t("watch.updhist.title")} onClose={onClose}>
    <div className="fx-panel release-history">
      {channel && <p className="fx-note">{t("watch.updhist.channelVersion", { version: channel.version })}</p>}
      {failed && <p className="fx-note">{t("watch.updhist.channelUnavailable")}</p>}
      {BUNDLED_RELEASE_NOTES.map((release) => <div className="release-item" key={release.version}>
        <h4>{release.version}</h4>
        <ul>{release.itemKeys.map((itemKey) => <li key={itemKey}>{t(itemKey)}</li>)}</ul>
      </div>)}
      <p className="fx-note">{t("watch.updhist.bundledSource")}</p>
      <div className="sheet-actions"><GlassButton className="primary" onClick={onClose}>{t("watch.common.close")}</GlassButton></div>
    </div>
  </Modal>;
}
