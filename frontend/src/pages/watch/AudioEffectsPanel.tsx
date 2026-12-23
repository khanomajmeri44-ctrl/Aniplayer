import { GlassButton, Modal } from "../../components/Ui";
import { useT } from "../../i18n";
import { EQ_GAIN_MAX, EQ_GAIN_MIN, bandLabel, EQ_BANDS, AUDIO_PRESETS, DEFAULT_AUDIO_EFFECTS, type AudioEffectSettings } from "../../lib/audioEffects";

/** 视频音效调节弹窗: 增益(100%–200%) + 10 段 EQ(±12dB) + 预设 + 重置。
 * 环境不支持 Web Audio 时由父组件直接不打开本面板(入口降级提示)。 */
export function AudioEffectsPanel({ settings, onChange, onClose }: {
  settings: AudioEffectSettings;
  onChange: (next: AudioEffectSettings) => void;
  onClose: () => void;
}) {
  const t = useT();
  const setBand = (index: number, value: number) => {
    const eq = settings.eq.map((band, i) => (i === index ? value : band));
    onChange({ ...settings, eq });
  };
  return <Modal title={t("watch.audiofx.title")} onClose={onClose}>
    <div className="fx-panel">
      <label className="fx-row">
        <span>{t("watch.audiofx.gain")}</span>
        <input type="range" min={100} max={200} step={5} value={Math.round(settings.gain * 100)}
          aria-label={`${t("watch.audiofx.gain")} ${Math.round(settings.gain * 100)}%`}
          onChange={(event) => onChange({ ...settings, gain: Number(event.target.value) / 100 })} />
        <b>{Math.round(settings.gain * 100)}%</b>
      </label>
      <div className="fx-preset-row">
        {AUDIO_PRESETS.map((preset) => <GlassButton key={preset.id}
          onClick={() => onChange({ ...settings, eq: [...preset.eq] })}>{t(preset.label)}</GlassButton>)}
      </div>
      <div className="fx-eq-grid">
        {EQ_BANDS.map((frequency, index) => <label className="fx-row" key={frequency}>
          <span>{bandLabel(index)}Hz</span>
          <input type="range" min={EQ_GAIN_MIN} max={EQ_GAIN_MAX} step={0.5} value={settings.eq[index] ?? 0}
            aria-label={`${bandLabel(index)}Hz ${settings.eq[index] ?? 0}dB`}
            onChange={(event) => setBand(index, Number(event.target.value))} />
          <b>{(settings.eq[index] ?? 0) > 0 ? "+" : ""}{(settings.eq[index] ?? 0).toFixed(1)}dB</b>
        </label>)}
      </div>
      <p className="fx-note">{t("watch.audiofx.note")}</p>
      <div className="sheet-actions">
        <GlassButton onClick={() => onChange({ gain: DEFAULT_AUDIO_EFFECTS.gain, eq: [...DEFAULT_AUDIO_EFFECTS.eq] })}>{t("watch.common.reset")}</GlassButton>
        <GlassButton className="primary" onClick={onClose}>{t("watch.common.done")}</GlassButton>
      </div>
    </div>
  </Modal>;
}
