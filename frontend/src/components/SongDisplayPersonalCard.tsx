import { SettingsHint } from "./SettingsHint";
import { useEffect, useRef, useState } from "react";
import { Clock, Music, RotateCcw } from "lucide-react";
import { tNow, useT } from "../i18n";
import type { Preferences } from "../types";
import {
  normalizeSongBadgeDurationSec,
  SONG_BADGE_DEFAULT_DURATION_SEC,
  SONG_BADGE_MAX_DURATION_SEC,
  SONG_BADGE_MIN_DURATION_SEC,
} from "./SongRecognitionBadge";
import "./SongDisplayPersonalCard.css";

const NEVER_SLIDER_VALUE = SONG_BADGE_MAX_DURATION_SEC + 1;
const DURATION_PRESETS: ReadonlyArray<{ value: number }> = [
  { value: 5 },
  { value: 10 },
  { value: 15 },
  { value: 30 },
  { value: 0 },
];

export function formatSongBadgeDurationLabel(seconds: number): string {
  const normalized = normalizeSongBadgeDurationSec(seconds);
  if (normalized === 0) return tNow("set.songcard.neverDismiss");
  if (normalized === SONG_BADGE_DEFAULT_DURATION_SEC) return tNow("set.songcard.secDefault", { n: normalized });
  return tNow("set.songcard.sec", { n: normalized });
}

/** 个人设置页（/account?tab=personal）独立 OP / ED / 剧中曲显示设置卡：
 * 仅在管理员开启声学识别功能后显示；气泡持续时间子项仅在管理员开启自动识曲后显示。 */
export function SongDisplayPersonalCard({
  preferences,
  onPreferences,
  acousticEnabled,
  songRecognizeEnabled,
}: {
  preferences?: Preferences;
  onPreferences?: (patch: Partial<Preferences>) => void;
  acousticEnabled: boolean;
  songRecognizeEnabled: boolean;
}) {
  const songBadgeEnabled = preferences?.song_badge_enabled !== false;
  const savedDuration = normalizeSongBadgeDurationSec(preferences?.song_badge_duration_sec);
  const [durationSec, setDurationSec] = useState<number>(savedDuration);
  const commitTimerRef = useRef(0);
  const t = useT();

  useEffect(() => {
    setDurationSec(savedDuration);
  }, [savedDuration]);

  useEffect(() => () => window.clearTimeout(commitTimerRef.current), []);

  if (!acousticEnabled) return null;

  const commitDuration = (nextSec: number, immediate = false) => {
    const normalized = normalizeSongBadgeDurationSec(nextSec);
    setDurationSec(normalized);
    window.clearTimeout(commitTimerRef.current);
    if (immediate) {
      onPreferences?.({ song_badge_duration_sec: normalized });
      return;
    }
    commitTimerRef.current = window.setTimeout(() => {
      onPreferences?.({ song_badge_duration_sec: normalized });
    }, 300);
  };

  const resetDefaults = () => {
    window.clearTimeout(commitTimerRef.current);
    setDurationSec(SONG_BADGE_DEFAULT_DURATION_SEC);
    onPreferences?.({
      song_badge_enabled: true,
      song_badge_duration_sec: SONG_BADGE_DEFAULT_DURATION_SEC,
    });
  };

  const sliderValue = durationSec === 0 ? NEVER_SLIDER_VALUE : durationSec;

  return (
    <section id="personal-song-badge" className="sub-style-personal-card song-personal-card settings-anchor-block">
      <div className="sub-style-personal-head">
        <div>
          <h3 style={{ display: "inline-flex", alignItems: "center", gap: 7 }}>
            <Music size={18} />{t("set.songcard.title")}
            <SettingsHint label={t("set.songcard.title")}>{songRecognizeEnabled ? t("set.songcard.toggleDescRich") : t("set.songcard.toggleDescPlain")}</SettingsHint>
          </h3>
        </div>
        <button type="button" className="sub-style-reset-btn" onClick={resetDefaults}>
          <RotateCcw size={12} />{t("set.songcard.reset")}
        </button>
      </div>

      <button
        type="button"
        className={`theme-glass-card theme-minimal-card${songBadgeEnabled ? " on" : ""}`}
        onClick={() => onPreferences?.({ song_badge_enabled: !songBadgeEnabled })}
        aria-pressed={songBadgeEnabled}
      >
        <Music size={22} className="theme-glass-icon" />
        <span className="theme-glass-text">
          <b>
            {t("set.songcard.toggleTitle")}{" "}
            <em className={songBadgeEnabled ? "on" : ""}>{songBadgeEnabled ? t("set.songcard.on") : t("set.songcard.off")}</em>
          </b>
        </span>
        <span className={`theme-switch${songBadgeEnabled ? " on" : ""}`} aria-hidden="true"><i /></span>
      </button>

      {songRecognizeEnabled && (
        <div className={`song-duration-card${songBadgeEnabled ? "" : " is-disabled"}`}>
          <div className="song-duration-head">
            <span className="song-duration-title">
              <Clock size={16} className="song-duration-icon" />
              <b>{t("set.songcard.durationTitle")}<SettingsHint label={t("set.songcard.durationTitle")}>{t("set.songcard.durationHint")}</SettingsHint></b>
            </span>
            <em className="song-duration-value">{formatSongBadgeDurationLabel(durationSec)}</em>
          </div>
          <div className="song-duration-slider-wrap">
            <input
              type="range"
              aria-label={t("set.songcard.durationTitle")}
              min={SONG_BADGE_MIN_DURATION_SEC}
              max={NEVER_SLIDER_VALUE}
              step={1}
              value={sliderValue}
              disabled={!songBadgeEnabled}
              onChange={(event) => {
                const raw = Number(event.target.value);
                commitDuration(raw >= NEVER_SLIDER_VALUE ? 0 : raw, false);
              }}
            />
            <div className="song-duration-scale" aria-hidden="true">
              <span>{t("set.songcard.sec", { n: 5 })}</span>
              <span>{t("set.songcard.sec", { n: 10 })}</span>
              <span>{t("set.songcard.sec", { n: 30 })}</span>
              <span>{t("set.songcard.sec", { n: 60 })}</span>
              <span>{t("set.songcard.neverDismiss")}</span>
            </div>
          </div>
          <div className="song-duration-presets" role="group" aria-label={t("set.songcard.presetsAria")}>
            {DURATION_PRESETS.map((preset) => {
              const active = durationSec === preset.value;
              return (
                <button
                  key={preset.value}
                  type="button"
                  className={`song-duration-pill${active ? " active" : ""}`}
                  aria-pressed={active}
                  disabled={!songBadgeEnabled}
                  onClick={() => commitDuration(preset.value, true)}
                >
                  {preset.value === 0 ? t("set.songcard.neverDismiss") : t("set.songcard.sec", { n: preset.value })}
                </button>
              );
            })}
          </div>
        </div>
      )}
    </section>
  );
}
