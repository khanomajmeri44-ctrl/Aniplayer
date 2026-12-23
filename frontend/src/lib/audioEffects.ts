// 视频音效 (2026-11-04 右键菜单): 增益 + 10 段 EQ 的纯参数逻辑与
// Web Audio 接线。AudioContext 惰性创建(必须在用户手势内 resume,
// 否则自动播放策略会把整条音频链挂起=静音); 元素经 createMediaElementSource
// 后音频只经图形输出, 因此只在用户首次调整(非默认)时 attach, 且播放器
// 按 playbackMediaKey 重建 <video> 元素时按需重建链路。
// 存储键用 ab-player-fx:{accountId}——ab-player-audio:{userId} 已被
// 音量/静音记忆占用(WatchPage.tsx rememberAudio), 不可复用。

import type { MessageKey } from "../i18n";

export const EQ_BANDS = [31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000] as const;
export const EQ_GAIN_MIN = -12;
export const EQ_GAIN_MAX = 12;

export type AudioEffectSettings = {
  /** 1.0–2.0, 1 = 不增益。 */
  gain: number;
  /** 与 EQ_BANDS 对齐的增益(dB)。 */
  eq: number[];
};

export const DEFAULT_AUDIO_EFFECTS: AudioEffectSettings = { gain: 1, eq: EQ_BANDS.map(() => 0) };

export type AudioPresetId = "original" | "vocal" | "bass" | "night";

/** 预设静态表：label 存消息键，消费方（AudioEffectsPanel）渲染时经 t() 解析。 */
export const AUDIO_PRESETS: { id: AudioPresetId; label: MessageKey; eq: number[] }[] = [
  { id: "original", label: "watch.audiofx.presetOriginal", eq: [0, 0, 0, 0, 0, 0, 0, 0, 0, 0] },
  // 人声增强: 300Hz–4kHz 抬升, 超低/超高略收。
  { id: "vocal", label: "watch.audiofx.presetVocal", eq: [-2, -1, 0, 2, 4, 4, 3, 1, 0, -1] },
  // 低音增强: 31–250Hz 抬升。
  { id: "bass", label: "watch.audiofx.presetBass", eq: [7, 6, 4, 2, 0, 0, 0, 0, 0, 0] },
  // 夜间: 压两端抬中频, 整体略降, 对话清晰不吵。
  { id: "night", label: "watch.audiofx.presetNight", eq: [-5, -4, -1, 1, 3, 3, 2, 0, -2, -4] },
];

const clampGain = (value: unknown): number => {
  const num = Number(value);
  if (!Number.isFinite(num)) return 1;
  return Math.max(1, Math.min(2, Math.round(num * 100) / 100));
};

const clampBand = (value: unknown): number => {
  const num = Number(value);
  if (!Number.isFinite(num)) return 0;
  return Math.max(EQ_GAIN_MIN, Math.min(EQ_GAIN_MAX, Math.round(num * 10) / 10));
};

export function normalizeAudioEffects(raw: unknown): AudioEffectSettings {
  const source = raw && typeof raw === "object" ? raw as Record<string, unknown> : {};
  const eqRaw = Array.isArray(source.eq) ? source.eq : [];
  return {
    gain: clampGain(source.gain),
    eq: EQ_BANDS.map((_band, index) => clampBand(eqRaw[index])),
  };
}

export function isDefaultAudioEffects(settings: AudioEffectSettings): boolean {
  return settings.gain === 1 && settings.eq.every((band) => band === 0);
}

/** dB → 线性增益倍数(用于 GainNode)。 */
export function dbToLinear(db: number): number {
  return Math.pow(10, db / 20);
}

export function bandLabel(index: number): string {
  const hz = EQ_BANDS[index] ?? 0;
  return hz >= 1000 ? `${hz / 1000}k` : String(hz);
}

const audioStorageKey = (accountId: string) => `ab-player-fx:${accountId}`;

export function loadAudioEffects(accountId: string): AudioEffectSettings {
  if (typeof localStorage === "undefined" || !accountId) return { gain: 1, eq: [...DEFAULT_AUDIO_EFFECTS.eq] };
  try {
    return normalizeAudioEffects(JSON.parse(localStorage.getItem(audioStorageKey(accountId)) || "null"));
  } catch {
    return { gain: 1, eq: [...DEFAULT_AUDIO_EFFECTS.eq] };
  }
}

export function saveAudioEffects(accountId: string, settings: AudioEffectSettings): void {
  if (typeof localStorage === "undefined" || !accountId) return;
  try {
    localStorage.setItem(audioStorageKey(accountId), JSON.stringify(settings));
  } catch {
    // 持久化失败不阻断本会话效果。
  }
}

type AudioContextCtor = new () => AudioContext;

function audioContextCtor(): AudioContextCtor | null {
  const scope = globalThis as { AudioContext?: AudioContextCtor; webkitAudioContext?: AudioContextCtor };
  return scope.AudioContext || scope.webkitAudioContext || null;
}

interface EffectChain {
  source: MediaElementAudioSourceNode;
  gain: GainNode;
  bands: BiquadFilterNode[];
}

/** 每 <video> 元素一条链(元素按 playbackMediaKey 重建后按需重建)。 */
export class AudioEffectsController {
  private context: AudioContext | null = null;
  private chains = new WeakMap<HTMLMediaElement, EffectChain>();
  private unsupported = false;

  get supported(): boolean {
    return !this.unsupported && audioContextCtor() != null;
  }

  /** 在用户手势内调用: 创建/恢复 AudioContext。失败即标记降级。 */
  ensureContext(): boolean {
    if (this.unsupported) return false;
    const Ctor = audioContextCtor();
    if (!Ctor) { this.unsupported = true; return false; }
    try {
      if (!this.context) this.context = new Ctor();
      if (this.context.state === "suspended") void this.context.resume();
      return true;
    } catch {
      this.unsupported = true;
      return false;
    }
  }

  private chainFor(video: HTMLMediaElement): EffectChain | null {
    if (!this.ensureContext() || !this.context) return null;
    // 安全闸: 元素一旦接入挂起的 context 就会静音。只在 running 状态接线;
    // suspended 时尝试 resume(需手势)并返回 null, 调用方按降级处理。
    if (this.context.state !== "running") {
      void this.context.resume().catch(() => undefined);
      return null;
    }
    const context = this.context;
    const existing = this.chains.get(video);
    if (existing) return existing;
    try {
      const source = context.createMediaElementSource(video);
      const bands = EQ_BANDS.map((frequency) => {
        const filter = context.createBiquadFilter();
        filter.type = "peaking";
        filter.frequency.value = frequency;
        filter.Q.value = 1.0;
        filter.gain.value = 0;
        return filter;
      });
      const gain = context.createGain();
      gain.gain.value = 1;
      let node: AudioNode = source;
      for (const filter of bands) { node.connect(filter); node = filter; }
      node.connect(gain);
      gain.connect(context.destination);
      const chain: EffectChain = { source, gain, bands };
      this.chains.set(video, chain);
      return chain;
    } catch {
      // 已接线的元素重复 createMediaElementSource 会抛 InvalidStateError。
      this.unsupported = true;
      return null;
    }
  }

  /** 应用设置; 返回是否成功接线(失败=环境不支持, 调用方降级隐藏)。 */
  apply(video: HTMLMediaElement | null, settings: AudioEffectSettings): boolean {
    if (!video) return false;
    if (isDefaultAudioEffects(settings)) {
      // 回到默认: 链路若已存在则置恒等(无法真正摘除 source), 语义等同直通。
      const chain = this.chains.get(video);
      if (chain) {
        chain.gain.gain.value = 1;
        chain.bands.forEach((band) => { band.gain.value = 0; });
      }
      return true;
    }
    const chain = this.chainFor(video);
    if (!chain) return false;
    chain.gain.gain.value = settings.gain;
    chain.bands.forEach((band, index) => { band.gain.value = settings.eq[index] ?? 0; });
    return true;
  }

  close(): void {
    try { this.context?.close(); } catch { /* already closed */ }
    this.context = null;
    this.chains = new WeakMap();
  }
}
