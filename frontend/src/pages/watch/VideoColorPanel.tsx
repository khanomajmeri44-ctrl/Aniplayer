import { GlassButton, Modal } from "../../components/Ui";
import { useT } from "../../i18n";
import type { WatchMessageKey } from "../../i18n/messages/zh-Hans/watch";
import { DEFAULT_VIDEO_COLOR, type VideoColorSettings } from "../../lib/videoColor";

/** 视频色彩调整弹窗: 三滑杆实时生效(父组件直接应用到 video.style.filter), 重置回默认。 */
export function VideoColorPanel({ settings, onChange, onClose }: {
  settings: VideoColorSettings;
  onChange: (next: VideoColorSettings) => void;
  onClose: () => void;
}) {
  const t = useT();
  const rows: { key: keyof VideoColorSettings; labelKey: WatchMessageKey }[] = [
    { key: "saturation", labelKey: "watch.colorfx.saturation" },
    { key: "brightness", labelKey: "watch.colorfx.brightness" },
    { key: "contrast", labelKey: "watch.colorfx.contrast" },
  ];
  return <Modal title={t("watch.colorfx.title")} onClose={onClose}>
    <div className="fx-panel">
      {rows.map(({ key, labelKey }) => <label className="fx-row" key={key}>
        <span>{t(labelKey)}</span>
        <input type="range" min={0} max={200} step={1} value={settings[key]}
          aria-label={`${t(labelKey)} ${settings[key]}`}
          onChange={(event) => onChange({ ...settings, [key]: Number(event.target.value) })} />
        <b>{settings[key]}%</b>
      </label>)}
      <p className="fx-note">{t("watch.colorfx.note")}</p>
      <div className="sheet-actions">
        <GlassButton onClick={() => onChange({ ...DEFAULT_VIDEO_COLOR })}>{t("watch.common.reset")}</GlassButton>
        <GlassButton className="primary" onClick={onClose}>{t("watch.common.done")}</GlassButton>
      </div>
    </div>
  </Modal>;
}
