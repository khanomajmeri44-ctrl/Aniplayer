import { useCallback, useEffect, useRef, useState } from "react";
import { BUFFER_GATE_THRESHOLDS, bufferGateAllows, bufferGateCanRequestPlay, gateStarvationStep, initialGateStarvation, videoBufferedAhead } from "../../lib/prebufferGate";
import { slowNativeRecovery, type SlowNativeInput } from "../../lib/nativeBufferRecovery";
import type { PlaybackMode } from "../../lib/playbackPolicy";
import { completedPlaybackEnd } from "../../lib/completedTranscode";
import { tNow, type TranslateFn } from "../../i18n";

/** 历史哨兵值：仅用于跨文件判定回退与会话内旧状态比较；展示文案经 networkBufferNotice() 取当前语言。 */
export const NETWORK_BUFFER_NOTICE = "正在缓冲…";

/** 网络缓冲提示的当前语言文案（调用时取值，供设置点使用）。 */
export function networkBufferNotice(): string {
  return tNow("watch.bufferGate.networkBuffer");
}

/** 结构化判定：bufferNotice 是否为网络缓冲提示（当前语言文案或历史哨兵）。
 * 替代跨文件对 HUD 文本做 includes/=== 匹配，非中文语言下判定不失效。 */
export function isNetworkBufferNotice(text: string, translate: TranslateFn = tNow): boolean {
  return text === translate("watch.bufferGate.networkBuffer") || text === NETWORK_BUFFER_NOTICE;
}

const HEALTHY_SEEK_THRESHOLDS = { ...BUFFER_GATE_THRESHOLDS, weakStart: 4 };

type GatePhase = "first-play" | "seek" | "rebuffer" | "recover" | "resume";
type Source = { file?: SlowNativeInput["source"]; quality?: number | null; burn?: boolean };
export type BufferGatePorts = {
  snapshot(): { video: HTMLVideoElement | null; terminal: boolean; hostPaused: boolean; preparing: boolean;
    duration: number; sourceStart: number; active: boolean; frontier: number; firstFrame: number; completedEnd?: number;
    mode: PlaybackMode; guest: boolean; burn: boolean; file?: SlowNativeInput["source"];
    quality: number | null; resumePending?: boolean; requestPending?: boolean; fallbackProfile?: string; weak: boolean };
  attempt(): number; intent(): boolean; seeking(): boolean; position(): number;
  recover(this: void, position: number, quality?: number | null, burn?: string | null, profile?: string | null,
    replaceKeys?: string[], packaging?: "original-hls"): Promise<boolean>;
  startLoad(): void; failed(reason: unknown): void; rejected(): void;
  record(kind: string, value?: number, detail?: string): void;
};

// A saved personal position may arrive before the room handshake. Once
// the host owns the clock, metadata and frame admission already follow it.
// Check the live role on every evaluation, including an existing timer.
function waitingForResume(state: ReturnType<BufferGatePorts["snapshot"]>): boolean {
  return !state.guest && Boolean(state.resumePending);
}

/** Owns the one gate lifetime, feedback and cancellation. Media/lease and room
 * authority remain with their existing owners via live ports. */
export function useWatchBufferGate(identity: string, ports: BufferGatePorts) {
  const latest = useRef(ports);
  useEffect(() => { latest.current = ports; });
  const bufferGateGenerationRef = useRef(0);
  const retiredGenerationRef = useRef(-1);
  const recoveryRef = useRef({ attempt: ports.attempt(), needed: false });
  const bufferGateTimerRef = useRef<number | null>(null);
  const bufferGateEvaluateRef = useRef<(() => void) | null>(null);
  const bufferGateWaitStartRef = useRef(0);
  const gateStarveRef = useRef(initialGateStarvation());
  const [bufferNotice, setBufferNotice] = useState<string | null>(null);
  const [transcodeCatchingUp, setTranscodeCatchingUp] = useState(false);
  const [autoplayBlocked, setAutoplayBlocked] = useState(false);
  const clearWait = useCallback(() => {
    if (bufferGateTimerRef.current !== null) window.clearTimeout(bufferGateTimerRef.current);
    bufferGateTimerRef.current = null;
    bufferGateEvaluateRef.current = null;
    bufferGateWaitStartRef.current = 0;
    gateStarveRef.current = initialGateStarvation();
    setBufferNotice(null);
    setTranscodeCatchingUp(false);
    setAutoplayBlocked(false);
  }, []);
  const cancel = useCallback(() => {
    bufferGateGenerationRef.current += 1;
    clearWait();
  }, [clearWait]);
  const observedAdvance = useCallback((video: HTMLVideoElement): boolean => {
    const p = latest.current, state = p.snapshot();
    if (state.video !== video || state.preparing || waitingForResume(state) || state.terminal || state.hostPaused
      || !p.intent() || p.seeking() || video.paused || video.seeking) return false;
    // The frame observer calls this only after actual playing advancement.
    // Retire the evaluator too, or its next heartbeat can pause playback again.
    recoveryRef.current.needed = false;
    retiredGenerationRef.current = bufferGateGenerationRef.current;
    clearWait();
    return true;
  }, [clearWait]);
  useEffect(() => {
    recoveryRef.current = { attempt: latest.current.attempt(), needed: false };
    cancel(); return cancel;
  }, [cancel, identity]);
  useEffect(() => {
    // A visible source failure ends waiting now; an explicit retry owns the
    // next source. Do not leave a timer promising recovery of a failed source.
    if (latest.current.snapshot().terminal) cancel();
  });
  const schedule = useCallback((phase: GatePhase, onReady?: () => void, source?: Source) => {
    // 已在等待时重入（如 onCanPlay 重复触发）：保留原起点，
    // 防止 max-wait 降级起点被反复重置而永不生效。
    if (bufferGateTimerRef.current === null) bufferGateWaitStartRef.current = Date.now();
    if (bufferGateTimerRef.current !== null) window.clearTimeout(bufferGateTimerRef.current);
    const gateStartedAt = bufferGateWaitStartRef.current || Date.now();
    const gateAttempt = latest.current.attempt();
    if (recoveryRef.current.attempt !== gateAttempt) recoveryRef.current = { attempt: gateAttempt, needed: false };
    // User cancellation removes timers, not evidence of actual starvation.
    // A later resume/canplay must not bypass an unfinished recovery.
    if (phase === "rebuffer" || phase === "recover") recoveryRef.current.needed = true;
    const gateGeneration = ++bufferGateGenerationRef.current;
    const evaluate = () => {
      if (gateGeneration !== bufferGateGenerationRef.current || gateGeneration === retiredGenerationRef.current
        || (latest.current.seeking() && phase !== "seek")) return;
      if (bufferGateTimerRef.current !== null) window.clearTimeout(bufferGateTimerRef.current);
      bufferGateTimerRef.current = null;
      const p = latest.current;
      const state = p.snapshot();
      const video = state.video;
      if (!video || gateAttempt !== p.attempt() || state.terminal) { cancel(); return; }
      if (!p.intent() || state.hostPaused) {
        cancel();
        return; // 用户暂停/访客模式：保留意图，不自动播放。
      }
      // A canplay/room heartbeat from the old media can arrive while a newer
      // attempt is attaching. Do not evaluate old buffered data with new coordinates.
      if (state.preparing) {
        bufferGateTimerRef.current = window.setTimeout(evaluate, 500);
        return;
      }
      // 直传 + preload=metadata 在 play() 前不会下载：先提到 auto，
      // 否则门槛陷入"等缓冲才播、不播就没缓冲"的死锁。
      if (video.preload !== "auto") video.preload = "auto";
      // 弱网首播同样使用 6 秒门槛（方案 §3.2 "已判定弱网的首播"），
      // max-wait 15 秒作为降级保底并记录触发。
      const weakNow = state.weak;
      // 坐标统一（唯一判断接口在 prebufferGate）：源真实总时长（绝对）、
      // 本次转码起点（绝对）、局部播放时间、已编码前沿（局部）。
      // EVENT duration is only a growing frontier; a validated completed lease
      // may instead supply its final short-tail end without changing metadata.
      const encodedFrontier = state.active && state.frontier > 0
        ? Math.max(0, state.frontier - state.sourceStart)
        : undefined;
      // The target is on an attachment that already presented frames. Two
      // segments are enough to resume the seek while the next segments load.
      const healthySeek = phase === "seek" && state.firstFrame > 0 && !state.guest && !recoveryRef.current.needed;
      const gate = bufferGateAllows({
        bufferedAheadSeconds: videoBufferedAhead(video),
        playbackRate: video.playbackRate || 1,
        contentDurationSeconds: completedPlaybackEnd(state.duration || 0, state.sourceStart,
          state.active ? state.completedEnd : undefined, video.duration),
        contentStartSeconds: state.sourceStart,
        localPlaybackSeconds: video.currentTime,
        encodedFrontierSeconds: encodedFrontier,
        weakNetwork: weakNow,
        recovering: phase === "rebuffer" || phase === "recover" || (phase === "resume" && recoveryRef.current.needed),
        resuming: phase === "resume" && state.firstFrame > 0 && !recoveryRef.current.needed,
        waitedMs: Date.now() - gateStartedAt,
        maxWaitMs: 15_000,
      }, healthySeek ? HEALTHY_SEEK_THRESHOLDS : BUFFER_GATE_THRESHOLDS);
      if (waitingForResume(state) || !bufferGateCanRequestPlay(gate, video)) {
        if (!video.paused) video.pause();
        const nativeRecovery = slowNativeRecovery({ waitedMs: Date.now() - gateStartedAt, firstFrame: Boolean(state.firstFrame),
          mode: state.mode, activeSource: Boolean(state.active), preparing: Boolean(state.preparing),
          ahead: videoBufferedAhead(video), guest: state.guest, burn: (source?.burn ?? state.burn),
          source: (source?.file ?? state.file), qualityHeight: source?.quality ?? state.quality, fallbackProfile: state.fallbackProfile });
        if (nativeRecovery) {
          p.record('direct_skip', Date.now() - gateStartedAt, nativeRecovery.kind === 'original-hls' ? 'original-packaging' : 'slow-initial-buffer');
          void p.recover(p.position(),
            nativeRecovery.kind === 'original-hls' ? (source?.file ?? state.file)?.height : undefined,
            nativeRecovery.kind === 'original-hls' ? null : undefined,
            nativeRecovery.kind === 'profile' ? nativeRecovery.profile : null, undefined,
            nativeRecovery.kind === 'original-hls' ? 'original-hls' : undefined)
            .catch((reason) => { p.failed(reason); });
          return;
        }
        p.record("buffer_gate_wait", Math.round(gate.requiredSeconds), `${phase} reason=${gate.reason} ahead=${videoBufferedAhead(video).toFixed(3)} cur=${video.currentTime} dur=${state.duration} start=${state.sourceStart} fr=${encodedFrontier}`);
        // 饥饿看门狗：心跳前沿已覆盖所需媒体而缓冲持续零增长 = hls.js
        // 加载引擎静默停摆（无 fatal 事件，现有恢复机制全部无感知）。
        // 先 startLoad 复活；持续饥饿则整会话重建，服务端覆盖复用会
        // 原样命中同一成品缓存，代价极小。
        const starvationAction = gateStarvationStep(gateStarveRef.current, {
          ahead: videoBufferedAhead(video),
          coversPosition: state.active && encodedFrontier !== undefined
            && encodedFrontier >= video.currentTime + gate.requiredSeconds + 0.5,
          seeking: video.seeking || latest.current.seeking(),
          requestPending: state.requestPending,
          now: Date.now(),
        });
        if (starvationAction === "start-load") {
          p.record("buffer_gate_starve", 6_000, `${phase} fr=${encodedFrontier?.toFixed(1)}`);
          p.startLoad();
        } else if (starvationAction === "rebuild") {
          p.record("buffer_gate_starve_rebuild", gateStarveRef.current.rebuilds, phase);
          void p.recover(p.position())
            .catch((reason) => { p.failed(reason); });
          return;
        }
        const awaitingEncodedMedia = encodedFrontier !== undefined && encodedFrontier + 0.05 < video.currentTime + gate.requiredSeconds;
        setBufferNotice(waitingForResume(state) ? tNow("watch.bufferGate.resumePosition")
          : gate.allowed ? tNow("watch.bufferGate.preparingVideo")
          : awaitingEncodedMedia ? tNow("watch.bufferGate.generatingVideo")
          : networkBufferNotice());
        if (!awaitingEncodedMedia) setTranscodeCatchingUp(false);
        bufferGateTimerRef.current = window.setTimeout(evaluate, 500);
        return;
      }
      p.record("buffer_gate_pass", gate.requiredSeconds, `${phase} reason=${gate.reason} ahead=${videoBufferedAhead(video).toFixed(3)}`);
      bufferGateWaitStartRef.current = 0;
      gateStarveRef.current = initialGateStarvation();
      setAutoplayBlocked(false);
      video.play().then(() => {
        if (gateGeneration === bufferGateGenerationRef.current && gateAttempt === p.attempt() && p.intent() && !p.snapshot().hostPaused) onReady?.();
      }).catch((reason: unknown) => {
        if (gateGeneration !== bufferGateGenerationRef.current || gateGeneration === retiredGenerationRef.current) return;
        const name = (reason as { name?: string })?.name || "";
        if (name === "AbortError" && gateAttempt === p.attempt() && gateGeneration === bufferGateGenerationRef.current && p.intent()) {
          // 新加载打断了 play()：这是加载期竞态而不是自动播放被拒，
          // 稍后重评（onCanPlay 也会再触发统一入口）。
          p.record("play_abort_retry", undefined, phase);
          bufferGateTimerRef.current = window.setTimeout(evaluate, 600);
          return;
        }
        // 浏览器拒绝自动播放（无手势）：显示播放按钮，不清除意图。
        p.record("autoplay_rejected", undefined, phase);
        setAutoplayBlocked(true);
        setBufferNotice(null);
        p.rejected();
      });
    };
    bufferGateEvaluateRef.current = evaluate;
    evaluate();
  }, [cancel]);
  return { bufferGateTimerRef, bufferGateEvaluateRef, bufferGateGenerationRef, bufferGateWaitStartRef,
    gateStarveRef, bufferNotice, setBufferNotice, transcodeCatchingUp, setTranscodeCatchingUp,
    autoplayBlocked, cancel, schedule, observedAdvance };
}
