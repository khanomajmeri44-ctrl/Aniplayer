import { Check } from "lucide-react";
import { useT } from "../../i18n";
import { automaticProfilesForSource, type PlaybackMode, type PlaybackProfile } from "../../lib/playbackPolicy";
import { isTierSelected, qualityTiersForSource } from "../../lib/qualityTiers";

type Props = {
  mode: PlaybackMode; sourceHeight: number; actualHeight: number | null; preparing: boolean;
  profiles: PlaybackProfile[]; options: { height: number; label: string }[];
  /** 手动模式请求的目标高度(高亮用); 缺省回退 actualHeight。 */
  manualHeight?: number | null;
  sourceAutoHeights?: number[];
  clientTranscode?: { enabled: boolean; editable: boolean; change: (enabled: boolean) => void };
  onMode: (mode: PlaybackMode) => void; onQuality: (height: number) => void;
};

/** 清晰度菜单 (2026-11-04 收敛): 固定标签集【原画X / 4K / 1080P / 720P / 自动】,
 * 只显示源真实存在的档位; 除原画外均为自动码率(转码)档, 原画优先直放。
 * 自动档位优先显示服务端提供的分辨率。 */
export function WatchQualityOptions({ mode, sourceHeight, actualHeight, preparing, profiles, options: _legacyOptions, manualHeight, sourceAutoHeights, clientTranscode, onMode, onQuality }: Props) {
  const t = useT();
  void _legacyOptions; // 后端 quality_options 仍有 480 等额外档; 展示层按 qualityTiersForSource 收敛。
  const tiers = qualityTiersForSource(sourceHeight);
  const autoHeights = mode === "auto" && sourceAutoHeights?.length ? sourceAutoHeights : null;
  const automatic = autoHeights
    ? [...new Set(autoHeights)].sort((a, b) => a - b).map(height => `${height}P`)
    : automaticProfilesForSource(profiles, sourceHeight).map(item => item.label);
  const bitrateOnly = Boolean(autoHeights && automatic.length === 1);
  const requestedManual = mode === "manual" ? (manualHeight ?? actualHeight) : null;
  return <>
    <div className="quality-mode-list quality-tier-list">
      {tiers.map((tier) => {
        const selected = isTierSelected(tier, { mode, manualHeight: requestedManual, actualHeight });
        return <button key={tier.key} type="button" className={selected ? "selected" : ""}
          onClick={() => {
            if (tier.kind === "original") onMode("original");
            else if (tier.kind === "auto") onMode("auto");
            else if (tier.height != null) onQuality(tier.height);
          }}>
          <span>
            <b>{tier.label}</b>
            {tier.kind === "original" && <small>{t("watch.quality.directOriginal")}</small>}
            {tier.kind === "tier" && <small>{t("watch.quality.tierAuto")}</small>}
            {tier.kind === "auto" && <small>{bitrateOnly ? t("watch.quality.autoKeepResolution") : t("watch.quality.autoAdjust")}</small>}
          </span>
          {selected && <Check size={16} />}
        </button>;
      })}
    </div>
    {clientTranscode && <label className="client-transcode-setting">
      <input type="checkbox" checked={clientTranscode.enabled} disabled={!clientTranscode.editable}
        onChange={event => clientTranscode.change(event.currentTarget.checked)} />
      <span>{t("watch.quality.clientTranscode")}</span>
      <small>{clientTranscode.editable ? t("watch.quality.ctEnabled") : t("watch.quality.ctNoPermission")}</small>
    </label>}
    {(mode === "auto" || mode === "data-saver") && automatic.length > 0 && <div className="menu-note">{t("watch.quality.autoTiersLabel")}{automatic.join(" / ")}{bitrateOnly ? t("watch.quality.bitrateOnlySuffix") : ""}
      {actualHeight ? t("watch.quality.currentOutput", { height: actualHeight }) : t("watch.quality.preparingShort")}</div>}
    {preparing && actualHeight && <div className="menu-note">{t("watch.quality.preparingOutput", { height: actualHeight })}</div>}
  </>;
}
