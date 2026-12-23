import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AdaptivePressure } from "../../lib/adaptivePressure";
import { activeLevelHeight, applyAutoHdFloor, applyConservativeStart, applyLevelCapping, configureSourceHeightAuto,
  tightenCappingForDowngrade, type HlsInstanceLike } from "../../lib/hlsAbr";
import { fragmentTransfer, MediaResourceLog, type FragmentTransfer } from "../../lib/mediaTransfer";
import { readNetworkHint, saveNetworkHint } from "../../lib/networkHint";
import { bufferedAheadSeconds, decideAutoDowngrade, levelCappingHeight, ThroughputEstimator,
  type PlaybackMode, type PlaybackProfile } from "../../lib/playbackPolicy";
import type { MeasuredRendition } from "../../lib/qualityEnvelope";
import { MeasuredQualitySession } from "./measuredQualitySession";
import { MeasuredLoadGuard, type LoadContext } from "./measuredLoadGuard";
import { MeasuredSupplyPressure } from "./measuredSupplyPressure";
import { MeasuredSmoothSwitch } from "./measuredSmoothSwitch";
import { MeasuredBudgetNotice, type MeasuredBudgetNoticeKind } from "./measuredBudgetNotice";
import { MeasuredAbrTrace, type MeasuredAbrSummary } from "./measuredAbrTrace";
import { MeasuredPrefetchPolicy, type PrefetchMode } from "./measuredPrefetch";
import { MeasuredRiskEstimator, RISK_ESTIMATOR_ENABLED } from "./measuredRisk";

type Video = Pick<HTMLVideoElement, "currentTime" | "playbackRate" | "paused" | "seeking" | "ended" | "buffered" | "src" | "currentSrc" | "videoHeight">;
type Hls = HlsInstanceLike & { bandwidthEstimate?: number;
  startPosition?: number; stopLoad?: () => void;
  startLoad?: (position: number, skipSeekToStartPosition?: boolean) => void };
export type AutoQualitySnapshot = {
  mode: PlaybackMode; sourceHeight: number; sourceHasPlayed: boolean; sourceStartedAt: number;
  loading: boolean; polling: boolean; intent: boolean; terminal: boolean; cooldownUntil: number;
  profileId: string | null; ladder: PlaybackProfile[]; stalls: number; manualHeight: number | null;
  video: Video; hls: Hls | null;
  controlledSeeking?: boolean; hostPaused?: boolean; saveData?: boolean;
};
type Ports = {
  read: () => AutoQualitySnapshot | null;
  changeProfile: (id: string, reason: string) => void;
  coolUntil: (at: number) => void; clearStalls: () => void;
  record: (kind: string, value?: number, detail?: string) => void;
  trace?: (summary: MeasuredAbrSummary) => void;
};

function loadContext(state: AutoQualitySnapshot): LoadContext {
  return { source: state.video.currentSrc || state.video.src, rate: state.video.playbackRate || 1,
    now: Date.now(), timeOrigin: performance.timeOrigin };
}

/** Chromium shifts currentTime from0 to the first fragment's PTS while
 * appending the initial MSE buffer. That native micro-seek is not user input. */
function initialNativeSeek(state: AutoQualitySnapshot): boolean {
  const time = Number(state.video.currentTime);
  return Boolean(state.video.seeking) && !state.sourceHasPlayed && state.controlledSeeking !== true
    && Number.isFinite(time) && time >= 0 && time < 1;
}

function blockingSeek(state: AutoQualitySnapshot): boolean {
  return state.controlledSeeking === true || (state.video.seeking && !initialNativeSeek(state));
}

/** Owns automatic quality events, payload evidence, pressure and timer cleanup. */
export function useWatchAdaptiveQuality(mode: PlaybackMode, ports: Ports, media: HTMLVideoElement | null = null) {
  const live = useRef(ports);
  useEffect(() => { live.current = ports; }, [ports]);
  const throughput = useRef(new ThroughputEstimator());
  const pressure = useRef(new AdaptivePressure());
  const resources = useRef(new MediaResourceLog());
  const latest = useRef<FragmentTransfer | null>(null);
  const recent = useRef<FragmentTransfer[]>([]);
  const measured = useRef<{ hls: Hls; session: MeasuredQualitySession; loads: MeasuredLoadGuard;
    supply: MeasuredSupplyPressure; notice: MeasuredBudgetNotice; playing: number | null;
    playingFragSn: number | null; smooth: MeasuredSmoothSwitch } | null>(null);
  const sourceHeightHls = useRef<Hls | null>(null);
  const abrTrace = useRef(new MeasuredAbrTrace());
  const abrAttachment = useRef(0);
  const abrEpoch = useRef(0);
  const prefetch = useRef(new MeasuredPrefetchPolicy());
  const prefetchMode = useRef<PrefetchMode>("normal");
  const risk = useRef(new MeasuredRiskEstimator());
  const [currentRendition, setCurrentRendition] = useState<MeasuredRendition | null>(null);
  const [networkLimited, setNetworkLimited] = useState(false);
  const [budgetNoticeKind, setBudgetNoticeKind] = useState<MeasuredBudgetNoticeKind | null>(null);
  const publishAbr = useCallback(() => {
    live.current.trace?.(abrTrace.current.summary(performance.now()));
  }, []);
  const updateNotice = useCallback(() => {
    const state = live.current.read(), active = measured.current;
    const eligible = state && active && active.hls === state.hls && state.mode === "auto"
      && state.hls?.autoLevelEnabled && state.intent && !state.hostPaused && !blockingSeek(state)
      && !state.polling && !state.terminal && !state.video.ended;
    if (!eligible) {
      active?.notice.reset(Date.now()); setNetworkLimited(false); setBudgetNoticeKind(null);
      return;
    }
    const rate = Number.isFinite(state.video.playbackRate) && state.video.playbackRate > 0 ? state.video.playbackRate : 1;
    const ahead = bufferedAheadSeconds(state.video.buffered, state.video.currentTime || 0);
    const presented = active.playing !== null
      ? active.session.confirmedRendition(active.playing, state.video.videoHeight) : null;
    const limited = active.notice.observe({ source: state.video.currentSrc || state.video.src,
      rate, now: Date.now(), ahead, budgetKbps: null, sample: null,
      selectedHeight: active.session.requestedRendition.height,
      presentedHeight: presented?.height ?? null });
    setNetworkLimited(limited);
    setBudgetNoticeKind(limited ? active.notice.currentKind : null);
  }, []);
  const updateRendition = useCallback(() => {
    const state = live.current.read(), active = measured.current;
    setCurrentRendition(state && active && state.mode === "auto" && state.hls === active.hls && active.playing !== null
      ? active.session.confirmedRendition(active.playing, state.video.videoHeight) : null);
    if (state && active && state.mode === "auto" && state.hls === active.hls && active.playing !== null
      && active.playingFragSn !== null && state.video.videoHeight > 0 && !blockingSeek(state)) {
      // No requestVideoFrameCallback is wired here, so a decoder resize only
      // confirms the already-playing fragment; it never fabricates frame proof.
      abrTrace.current.observePresented({ at: performance.now(), wallAt: Date.now(),
        attachmentId: abrAttachment.current, epoch: abrEpoch.current,
        level: active.playing, decoderHeight: state.video.videoHeight,
        fragSn: active.playingFragSn, evidence: "frag-changed", appliedLevel: active.playing });
      publishAbr();
    }
    updateNotice();
  }, [publishAbr, updateNotice]);
  const recordAbrTarget = useCallback((
    state: AutoQualitySnapshot,
    active: { hls: Hls; session: MeasuredQualitySession } | null,
    decision: { point: MeasuredRendition; index: number; budgetKbps: number | null } | null,
    kind: string,
    riskKbps: number | null,
  ) => {
    if (!active || !state.hls || active.hls !== state.hls) return;
    const point = decision?.point ?? active.session.requestedRendition;
    const level = decision?.index ?? active.session.requestedLevel;
    const ahead = bufferedAheadSeconds(state.video.buffered, state.video.currentTime || 0);
    const rate = Number.isFinite(state.video.playbackRate) && state.video.playbackRate > 0 ? state.video.playbackRate : 1;
    const config = (state.hls as unknown as { config?: { maxBufferLength?: number } }).config;
    abrTrace.current.observeTick({
      at: performance.now(), wallAt: Date.now(),
      source: state.video.currentSrc || state.video.src || "",
      aheadMediaSeconds: ahead, aheadWallSeconds: ahead / rate, rate,
      stalls: state.stalls, riskKbps, budgetKbps: decision?.budgetKbps ?? null,
      selectedIndex: level, selectedId: point.id, targetIndex: level, targetId: point.id,
      targetHeight: point.height, targetKbps: point.measured_kbps, kind,
      requestedLevel: level, appliedLevel: state.hls.currentLevel,
      maxBufferLength: typeof config?.maxBufferLength === "number" ? config.maxBufferLength : null,
      actualBufferSeconds: ahead, sourceHasPlayed: state.sourceHasPlayed,
      phaseTag: active?.hls === state.hls && active?.session.stage === "startup" ? "startup"
        : active?.hls === state.hls && active?.session.stage === "recovering" ? "recovering"
        : state.stalls > 0 ? "weak" : "steady",
      prefetchMode: prefetchMode.current,
    });
    publishAbr();
  }, [publishAbr]);
  const applyPrefetch = useCallback((state: AutoQualitySnapshot,
    active: { hls: Hls; session: MeasuredQualitySession; loads: MeasuredLoadGuard } | null,
    source: string, rate: number, now: number) => {
    if (state.mode !== "auto" || !state.hls) return;
    const targetKbps = active?.session.requestedRendition.measured_kbps
      ?? (state.hls.currentLevel >= 0 ? Number(state.hls.levels?.[state.hls.currentLevel]?.bitrate || 0) / 1000 : null);
    const sample = latest.current;
    const fresh = sample && sample.source === source && sample.rate === rate && now >= sample.at && now - sample.at <= 10000;
    const ahead = bufferedAheadSeconds(state.video.buffered, state.video.currentTime || 0);
    const inflight = active?.hls === state.hls
      ? active.loads.inflight({ source, rate, now, timeOrigin: performance.timeOrigin }) : null;
    const payloadMs = inflight ? now - inflight.firstAt : 0;
    const inflightSlow = Boolean(inflight && payloadMs >= 2000 && inflight.loaded >= 32768
      && inflight.total - inflight.loaded > 32768 && targetKbps !== null && Number.isFinite(targetKbps)
      && inflight.loaded * 8 / Math.max(payloadMs, 1) < targetKbps * rate * 0.9);
    const decision = prefetch.current.observe({ now, saveData: state.saveData === true,
      stallsIn30s: state.stalls, sampleFresh: Boolean(fresh), inflightSlow,
      riskKbps: fresh ? (RISK_ESTIMATOR_ENABLED ? risk.current.current(throughput.current.kbps) : throughput.current.kbps) : null,
      targetKbps: targetKbps !== null && Number.isFinite(targetKbps) && targetKbps > 0 ? targetKbps : null,
      rate, actualBufferSeconds: ahead, paused: state.video.paused || !state.intent,
      hidden: typeof document !== "undefined" && document.hidden,
      sourceHasPlayed: state.sourceHasPlayed,
      lowDefFallback: active?.hls === state.hls && active.session.requestedRendition.height < 720
        && active.session.recipe.renditions.some(point => point.height >= 720) });
    prefetchMode.current = decision.mode;
    const config = (state.hls as unknown as { config?: { maxBufferLength?: number; maxMaxBufferLength?: number } }).config;
    if (config) {
      config.maxBufferLength = decision.cap;
      config.maxMaxBufferLength = decision.maxMaxBufferLength;
    }
    if (decision.changed) live.current.record("abr_prefetch", decision.cap, decision.mode);
  }, []);
  const clearEvidence = useCallback(() => {
    pressure.current.reset(); latest.current = null; recent.current = []; risk.current.reset();
    measured.current?.session.resetEvidence(Date.now());
    measured.current?.supply.reset();
    if (measured.current) measured.current.playingFragSn = null;
    measured.current?.notice.reset(Date.now()); setNetworkLimited(false); setBudgetNoticeKind(null);
    measured.current?.smooth.reset();
    live.current.clearStalls();
  }, []);
  const interrupt = useCallback(() => {
    clearEvidence(); measured.current?.loads.reset(Date.now());
  }, [clearEvidence]);
  const rateChanged = useCallback(() => {
    const epoch = ++abrEpoch.current;
    abrTrace.current.lifecycle("rate", performance.now(), epoch);
    prefetch.current.resetHealth(); publishAbr();
    clearEvidence(); measured.current?.loads.fenceProofs(Date.now());
  }, [clearEvidence, publishAbr]);
  const reset = useCallback(() => {
    const epoch = ++abrEpoch.current;
    abrTrace.current.lifecycle("source", performance.now(), epoch);
    prefetch.current.reset(); prefetchMode.current = "normal"; publishAbr();
    interrupt(); throughput.current.reset(); resources.current.clear();
  }, [interrupt, publishAbr]);
  const seeking = useCallback(() => {
    const state = live.current.read();
    if (state && initialNativeSeek(state)) return;
    const epoch = ++abrEpoch.current;
    abrTrace.current.lifecycle("seek", performance.now(), epoch);
    prefetch.current.resetHealth(); publishAbr();
    interrupt();
  }, [interrupt, publishAbr]);

  useEffect(() => {
    if (!media) return;
    media.addEventListener("seeking", seeking);
    media.addEventListener("ratechange", rateChanged);
    media.addEventListener("resize", updateRendition);
    media.addEventListener("emptied", updateRendition);
    return () => {
      media.removeEventListener("seeking", seeking);
      media.removeEventListener("ratechange", rateChanged);
      media.removeEventListener("resize", updateRendition);
      media.removeEventListener("emptied", updateRendition);
    };
  }, [media, seeking, rateChanged, updateRendition]);

  useEffect(() => {
    if (typeof PerformanceObserver === "undefined") return;
    const evidence = resources.current;
    const observer = new PerformanceObserver((list) => {
      evidence.add(list.getEntries().filter((entry) => entry.entryType === "resource") as PerformanceResourceTiming[]);
    });
    try { observer.observe({ type: "resource", buffered: true }); }
    catch { observer.disconnect(); return; }
    return () => { observer.disconnect(); evidence.clear(); };
  }, []);

  const evaluate = useCallback((allowSmooth = false) => {
    const owner = live.current, state = owner.read();
    if (!state) { setNetworkLimited(false); return; }
    const video = state.video;
    const active = measured.current;
    const context = loadContext(state), { source, rate, now } = context;
    const pendingEmergency = active?.hls === state.hls && active?.loads.pending(context);
    // Read the public engine fallback before reasserting our one-fragment force.
    const emergencyLevel = pendingEmergency && state.mode === "auto" && state.hls?.autoLevelEnabled
      ? state.hls.nextAutoLevel : -1;
    const ahead = bufferedAheadSeconds(video.buffered, video.currentTime || 0);
    applyPrefetch(state, active, source, rate, now);
    const noticeEligible = active?.hls === state.hls && state.hls?.autoLevelEnabled && state.mode === "auto"
      && state.intent && !state.hostPaused && !blockingSeek(state) && !state.polling
      && !state.terminal && !video.ended;
    updateNotice();
    if (allowSmooth && active?.hls === state.hls && state.hls?.autoLevelEnabled && state.mode === "auto"
      && state.intent && !state.hostPaused && !blockingSeek(state) && !state.polling
      && !state.terminal && !video.ended && state.hls.stopLoad && state.hls.startLoad) {
      const load = active.loads.inflight(context);
      const ceilingKbps = active.supply.observe({ load, source, rate, now, ahead });
      const decision = load && ceilingKbps !== null && active.session.supplyCeiling({ source, rate, now,
        level: load.level, ceilingKbps, remainingBytes: load.total - load.loaded, mediaSeconds: load.mediaSeconds });
      if (load && decision && active.loads.emergency(load.data, context)) {
        latest.current = null; recent.current = []; active.smooth.reset(); active.supply.committed(now);
        // Before the first resumed frame, media.currentTime may still be0.
        // Preserve the public startup position and its original seek authority.
        const startupPosition = state.hls.startPosition;
        const position = !state.sourceHasPlayed && typeof startupPosition === "number"
          && Number.isFinite(startupPosition) && startupPosition >= 0 ? startupPosition : video.currentTime;
        state.hls.stopLoad();
        state.hls.startLevel = decision.index;
        state.hls.nextAutoLevel = decision.index;
        state.hls.startLoad(position, state.sourceHasPlayed);
        owner.record("abr_measured_supply", decision.point.measured_kbps, decision.point.id);
        recordAbrTarget(state, active, decision, "supply", null);
        return;
      }
    } else if (allowSmooth) active?.supply.reset();
    if (pendingEmergency && active && state.mode === "auto" && state.hls?.autoLevelEnabled
      && !state.polling && !blockingSeek(state) && !video.ended && !state.terminal) {
      const decision = active.session.emergencyCeiling({ source, rate, now, level: emergencyLevel });
      state.hls.nextAutoLevel = active.session.requestedLevel;
      active.smooth.reset();
      if (decision) owner.record("abr_measured_emergency", decision.point.measured_kbps, decision.point.id);
      recordAbrTarget(state, active, decision, "emergency", null);
      // Preserve an accepted safety ceiling while paused, without play/seek or
      // new throughput decisions. Old fast proof cannot undo an unfinished load.
      return;
    }
    if (state.mode === "auto" && !state.terminal && active?.hls === state.hls && state.hls?.autoLevelEnabled) {
      // Pause/seek suppress new decisions, but HLS may continue prefetching.
      // Preserve the measured target after its one-fragment force is consumed.
      state.hls.nextAutoLevel = active.session.requestedLevel;
    }
    const ownsMeasured = active?.hls === state.hls && Boolean(state.hls?.autoLevelEnabled);
    if (state.mode !== "auto" || (state.loading && !state.sourceHasPlayed && !ownsMeasured) || state.polling || blockingSeek(state)
      || !state.intent || video.ended || state.terminal) {
      pressure.current.reset();
      active?.supply.reset();
      if (state.mode !== "auto" || state.polling || blockingSeek(state) || state.terminal) active?.loads.reset(now);
      return;
    }
    const sample = latest.current;
    const fresh = sample && sample.source === source && sample.rate === rate && now >= sample.at && now - sample.at <= 10000;
    if (active?.hls === state.hls && state.hls?.autoLevelEnabled) {
      const instantaneous = fresh ? sample.bytes * 8 / Math.max(sample.downloadSeconds * 1000, 1) : null;
      // A completed payload bounds the smoothed estimate for this decision;
      // faster history must not overrule the latest slower delivery evidence.
      const riskKbps = RISK_ESTIMATOR_ENABLED ? risk.current.current(throughput.current.kbps) : null;
      const budgetEvidence = instantaneous === null ? null
        : riskKbps ?? Math.min(throughput.current.kbps ?? instantaneous, instantaneous);
      const previous = active.session.requestedRendition;
      const decision = active.session.evaluate({ source, rate, now, sample,
        throughputKbps: budgetEvidence, bufferedAhead: ahead, stalls: state.stalls });
      if (noticeEligible) {
        const presented = active.playing !== null
          ? active.session.confirmedRendition(active.playing, state.video.videoHeight) : null;
        const limited = active.notice.observe({ source, rate, now, ahead,
          budgetKbps: decision.budgetKbps, sample: fresh ? sample : null,
          selectedHeight: active.session.requestedRendition.height,
          presentedHeight: presented?.height ?? null });
        setNetworkLimited(limited);
        setBudgetNoticeKind(limited ? active.notice.currentKind : null);
      }
      // nextAutoLevel is the public, one-fragment force. Reassert it after a
      // completed load; keep the HLS/MSE owner and let engine errors recover.
      // A switch tick during startup/recovery must reach its target before a
      // smooth replacement may flush the buffer; a held target may replace.
      state.hls.nextAutoLevel = decision.index;
      active.smooth.request(decision.index, decision.point.quality > previous.quality);
      // Only a held target that is also the budget-supported endpoint may
      // replace buffered data; an intermediate startup/recovery rung must not
      // flush future fragments.
      if (decision.kind !== "switch" && active.session.targetLevel === decision.index
        && allowSmooth && active.smooth.apply({ hls: state.hls, time: video.currentTime, rate, ahead,
          hasPlayed: state.sourceHasPlayed, paused: video.paused, loading: state.loading,
          targetKbps: decision.point.measured_kbps, budgetKbps: decision.budgetKbps })) {
        owner.record("abr_measured_smooth_request", decision.point.measured_kbps,
          `${decision.point.id} auto=${state.hls.autoLevelEnabled}`);
      }
      if (ahead >= 12 * Math.max(1, rate)) owner.clearStalls();
      if (decision.kind !== "hold") owner.record(`abr_measured_${decision.kind}`, decision.point.measured_kbps,
        `${decision.point.id} quality=${decision.point.quality} budget=${decision.budgetKbps}`);
      recordAbrTarget(state, active, decision, decision.kind, budgetEvidence);
      return;
    }
    if (sourceHeightHls.current && state.hls === sourceHeightHls.current) return;
    if (now < state.cooldownUntil || (state.sourceStartedAt > 0 && now - state.sourceStartedAt < 4000)) return;
    let current = state.profileId;
    if (current === "auto" && state.hls?.autoLevelEnabled) {
      const active = activeLevelHeight(state.hls);
      if (!active) return;
      current = state.ladder.filter((tier) => tier.height <= active).at(-1)?.id ?? null;
    }
    const decision = decideAutoDowngrade({ currentProfileId: current, ladder: state.ladder,
      sourceHeight: state.sourceHeight || video.videoHeight, throughputKbps: fresh ? throughput.current.kbps : null,
      bufferedAheadSeconds: ahead, fragDownloadSeconds: fresh ? sample.downloadSeconds : null,
      fragMediaSeconds: fresh ? sample.mediaSeconds : null, recentStalls: state.stalls,
      playbackRate: rate, cooldownActive: false });
    const allowed = pressure.current.allow({ source, rate, at: now, sample: fresh ? sample : null,
      pressure: decision.action === "downgrade", stalls: state.stalls });
    if (decision.action === "downgrade" && allowed) {
      if (state.profileId === "auto" && state.hls?.autoLevelEnabled) {
        const floor = (state.sourceHeight || video.videoHeight) >= 720 ? 720 : 0;
        const capped = tightenCappingForDowngrade(state.hls, state.hls.levels || [], floor);
        if (capped !== null) {
          owner.coolUntil(now + 30000); owner.clearStalls();
          owner.record("abr_cap_downgrade", capped); return;
        }
      }
      owner.changeProfile(decision.toId, decision.reason); return;
    }
    if (ahead >= 12) {
      owner.clearStalls();
      const proofs = recent.current.filter((item) => item.source === source && item.rate === rate && now - item.at <= 10000);
      // 释放后恢复的上限是 1080(下行 applyLevelCapping(state.hls, 1080)), 门槛只能按
      // ≤1080 层的最大码率算: >1080 阶梯若用全阶梯最高层, 带宽介于「稳 1080 不稳 2160」
      // 时 capping 永远停在 720 无法恢复。
      const releasableKbps = Math.max(0, ...(state.hls?.levels || [])
        .filter((level) => !level.height || level.height <= 1080)
        .map((level) => Number(level.maxBitrate || level.bitrate || 0) / 1000));
      if (state.hls?.autoLevelEnabled && state.hls.autoLevelCapping >= 0 && proofs.length >= 2 && releasableKbps > 0
        && fresh && (throughput.current.kbps || 0) * 0.65 >= releasableKbps * rate) {
        state.hls.autoLevelCapping = -1;
        if ((state.sourceHeight || video.videoHeight) >= 720) applyLevelCapping(state.hls, 1080);
        owner.record("abr_cap_release", throughput.current.kbps ?? undefined);
      }
    }
  }, [applyPrefetch, recordAbrTarget, updateNotice]);

  useEffect(() => {
    if (mode !== "auto") return;
    const timer = window.setInterval(() => evaluate(true), 1500);
    return () => window.clearInterval(timer);
  }, [mode, evaluate]);

  useEffect(() => () => {
    abrTrace.current.endAttachment("unmount", "not-observed", performance.now());
    publishAbr();
  }, [publishAbr]);

  const configure = useCallback((hls: Hls, attachment?: { profileId: string | null; measuredRecipe?: unknown; manifestUrl?: string; sourceHeightAdaptive?: number }) => {
    const owner = live.current, state = owner.read();
    if (!state || state.hls !== hls) return;
    prefetch.current.reset();
    prefetchMode.current = "normal";
    const attachmentId = ++abrAttachment.current;
    const epoch = ++abrEpoch.current;
    abrTrace.current.beginAttachment({ at: performance.now(), wallAt: Date.now(), attachmentId, epoch, recipeId: "" });
    publishAbr();
    measured.current = null;
    sourceHeightHls.current = null;
    setCurrentRendition(null); setNetworkLimited(false);
    if (state.mode !== "auto") {
      if (hls.config) {
        const config = hls.config as { minAutoBitrate?: number; maxBufferLength?: number; maxMaxBufferLength?: number };
        config.minAutoBitrate = 0;
        config.maxBufferLength = 60;
        config.maxMaxBufferLength = 120;
      }
      const cap = levelCappingHeight(state.mode, state.manualHeight);
      if (cap) applyLevelCapping(hls, cap);
      return;
    }
    const sourceHeight = state.sourceHeight || state.video.videoHeight;
    const hint = readNetworkHint();
    const rate = state.video.playbackRate;
    const initialBudgetKbps = hint !== null && Number.isFinite(rate) && rate > 0 ? hint * 0.65 / rate : undefined;
    const startedAt = Date.now();
    const session = attachment?.manifestUrl && MeasuredQualitySession.attach({
      recipe: attachment.measuredRecipe, levels: hls.levels || [], manifestUrl: attachment.manifestUrl,
      origin: window.location.origin, sourceHeight: state.sourceHeight > 0 ? state.sourceHeight : undefined,
      startedAt, initialBudgetKbps });
    if (session) {
      interrupt();
      const minimumKbps = Math.min(...session.recipe.renditions.map(point => point.measured_kbps));
      const hdPoints = session.recipe.renditions.filter(point => point.height >= 720);
      const hdFloorKbps = hdPoints.length
        ? Math.min(...hdPoints.map(point => point.measured_kbps)) : minimumKbps;
      measured.current = { hls, session, loads: new MeasuredLoadGuard(startedAt), supply: new MeasuredSupplyPressure(),
        notice: new MeasuredBudgetNotice(minimumKbps, startedAt, hdFloorKbps),
        playing: null, playingFragSn: null, smooth: new MeasuredSmoothSwitch() };
      abrTrace.current.setRecipeId(session.recipe.recipe_id);
      if (hls.config) hls.config.minAutoBitrate = 0;
      hls.autoLevelCapping = -1;
      hls.startLevel = session.initialLevel;
      hls.nextAutoLevel = session.initialLevel;
      recordAbrTarget(state, measured.current, null, "start", null);
      owner.record("abr_measured_start", session.initialLevel, session.recipe.recipe_id);
      return;
    }
    // The manifest can arrive before the successful attachment publishes the
    // active profile. Use the profile owned by this request when supplied;
    // an explicit null must not inherit the previous stream's profile.
    const fixed = state.ladder.find((tier) => tier.id === (attachment ? attachment.profileId : state.profileId));
    if (hls.levels?.length === 1 && fixed && fixed.height >= Math.min(sourceHeight || 720, 720)) {
      // A fixed media playlist has no master RESOLUTION/BANDWIDTH tags.
      // Its requested encode is already bounded; absence of a second level
      // must not turn every1080 source into an unrelated720 rebuild.
      if (hls.config) hls.config.minAutoBitrate = 0;
      return;
    }
    if (attachment?.sourceHeightAdaptive && configureSourceHeightAuto(hls, attachment.sourceHeightAdaptive, initialBudgetKbps)) {
      sourceHeightHls.current = hls;
      owner.record("abr_source_height", attachment.sourceHeightAdaptive);
      return;
    }
    const bounded = applyAutoHdFloor(hls, sourceHeight);
    if (!bounded && sourceHeight >= 720 && (hls.levels?.length || 0) > 0) {
      owner.changeProfile("p720", "正在准备自动高清播放"); return;
    }
    const height = hint !== null && hint >= 6000 ? 1080 : Math.min(sourceHeight || 720, 720);
    applyConservativeStart(hls, height);
    owner.record("abr_start", height, `auto=${hls.autoLevelEnabled} hint=${hint ?? "none"}`);
  }, [interrupt, publishAbr, recordAbrTarget]);

  const levelSwitched = useCallback((hls: Hls, levelIndex: number) => {
    const owner = live.current, state = owner.read();
    if (!state || state.hls !== hls) return;
    const height = Number(hls.levels?.[levelIndex]?.height || 0);
    owner.record("level_switch", height || levelIndex, `auto=${hls.autoLevelEnabled}`);
    abrTrace.current.observeLevelSwitched({ at: performance.now(), level: levelIndex });
    publishAbr();
  }, [publishAbr]);

  const fragmentLoading = useCallback((hls: Hls, data: Parameters<typeof fragmentTransfer>[0]) => {
    const state = live.current.read(), active = measured.current;
    if (!state || state.hls !== hls || active?.hls !== hls || state.mode !== "auto" || state.polling
      || blockingSeek(state) || state.terminal || state.video.ended) return;
    active.loads.loading(data, loadContext(state));
    abrTrace.current.observeRequest({ at: performance.now(), wallAt: Date.now(),
      attachmentId: abrAttachment.current, epoch: abrEpoch.current,
      level: typeof data.frag?.level === "number" && Number.isSafeInteger(data.frag.level) ? data.frag.level : -1,
      fragSn: typeof data.frag?.sn === "number" ? data.frag.sn : null,
      partIndex: typeof data.part?.index === "number" ? data.part.index : null,
      attempt: data.stats?.retry ?? 0, start: true });
    publishAbr();
  }, [publishAbr]);
  const fragmentEmergencyAborted = useCallback((hls: Hls, data: Parameters<typeof fragmentTransfer>[0]) => {
    const owner = live.current, state = owner.read(), active = measured.current;
    if (!state || state.hls !== hls || active?.hls !== hls || state.mode !== "auto" || !hls.autoLevelEnabled
      || !state.intent || state.polling || blockingSeek(state) || state.terminal || state.video.ended) return;
    const context = loadContext(state);
    if (!active.loads.emergency(data, context)) return;
    latest.current = null; recent.current = [];
    active.session.resetEvidence(context.now);
    const decision = active.session.emergencyCeiling({ ...context, level: hls.nextAutoLevel });
    hls.nextAutoLevel = active.session.requestedLevel;
    active.smooth.reset();
    if (decision) owner.record("abr_measured_emergency", decision.point.measured_kbps, decision.point.id);
    recordAbrTarget(state, active, decision, "emergency", null);
  }, [recordAbrTarget]);
  const fragmentBuffered = useCallback((hls: Hls, data: Parameters<typeof fragmentTransfer>[0]) => {
    const owner = live.current, state = owner.read();
    if (!state || state.hls !== hls) return;
    const active = measured.current;
    if (active?.hls === hls && !active.loads.acceptsProofStart(data, loadContext(state))) { evaluate(); return; }
    const url = data.frag?.url, start = data.stats?.loading?.start;
    if (url && typeof start === "number") {
      const entries = typeof performance === "undefined" ? [] : performance.getEntriesByName(url);
      resources.current.add(entries.filter((entry) => entry.entryType === "resource") as PerformanceResourceTiming[]);
      const sample = fragmentTransfer(data, resources.current.find(url, start), {
        source: state.video.currentSrc || state.video.src, rate: state.video.playbackRate || 1, at: Date.now(), timeOrigin: performance.timeOrigin });
      if (sample && Date.now() - sample.at <= 10000 && !recent.current.some((item) => item.id === sample.id && item.source === sample.source)) {
        throughput.current.sample(sample.bytes, sample.downloadSeconds * 1000);
        risk.current.sample(sample.id, sample.bytes * 8 / Math.max(sample.downloadSeconds * 1000, 1));
        saveNetworkHint(throughput.current.kbps);
        if (!blockingSeek(state)) {
          latest.current = sample;
          recent.current = [...recent.current.filter((item) => item.source === sample.source && item.rate === sample.rate
            && sample.at - item.at <= 10000), sample].slice(-8);
        }
        owner.record("media_transfer", throughput.current.kbps ?? undefined,
          `payload_ms=${Math.round(sample.downloadSeconds * 1000)} wait_ms=${Math.round(sample.waitSeconds * 1000)}`);
      }
    }
    evaluate();
  }, [evaluate]);
  const fragmentLoaded = useCallback((hls: Hls, data: Parameters<typeof fragmentTransfer>[0]) => {
    const owner = live.current, state = owner.read(), active = measured.current;
    if (!state || state.hls !== hls || active?.hls !== hls) return;
    const context = loadContext(state), pending = active.loads.pending(context);
    abrTrace.current.observeRequest({ at: performance.now(), wallAt: Date.now(),
      attachmentId: abrAttachment.current, epoch: abrEpoch.current,
      level: typeof data.frag?.level === "number" && Number.isSafeInteger(data.frag.level) ? data.frag.level : -1,
      fragSn: typeof data.frag?.sn === "number" ? data.frag.sn : null,
      partIndex: typeof data.part?.index === "number" ? data.part.index : null,
      attempt: data.stats?.retry ?? 0, start: false, end: true });
    publishAbr();
    if (active.loads.complete(data, context) && pending && state.mode === "auto" && hls.autoLevelEnabled
      && !state.polling && !blockingSeek(state) && !state.terminal && !state.video.ended) {
      // Native ABR can lower again asynchronously without another emergency
      // event, then consume nextAutoLevel before our timer. The successfully
      // loaded replacement is the authoritative cost ceiling in that race.
      // Retain this already-pending safety ceiling across a user pause too;
      // it does not resume playback or admit new throughput-based decisions.
      const decision = active.session.emergencyCeiling({ ...context, level: data.frag?.level ?? -1 });
      hls.nextAutoLevel = active.session.requestedLevel;
      active.smooth.reset();
      if (decision) owner.record("abr_measured_emergency", decision.point.measured_kbps, decision.point.id);
      recordAbrTarget(state, active, decision, "emergency", null);
    }
    fragmentBuffered(hls, data);
  }, [fragmentBuffered, publishAbr, recordAbrTarget]);
  const fragmentChanged = useCallback((hls: Hls, index: number, data?: { frag?: { sn?: number | string } }) => {
    const active = measured.current;
    if (active?.hls !== hls) return;
    const state = live.current.read();
    const fragSn = typeof data?.frag?.sn === "number" ? data.frag.sn : null;
    active.playing = index;
    active.playingFragSn = fragSn;
    if (state) {
      abrTrace.current.observePresented({ at: performance.now(), wallAt: Date.now(),
        attachmentId: abrAttachment.current, epoch: abrEpoch.current,
        level: index, decoderHeight: state.video.videoHeight,
        fragSn, evidence: "frag-changed", appliedLevel: index });
      publishAbr();
    }
    updateRendition();
  }, [publishAbr, updateRendition]);
  const detach = useCallback((hls: Hls) => {
    if (sourceHeightHls.current === hls) sourceHeightHls.current = null;
    if (measured.current?.hls !== hls) return;
    prefetch.current.reset();
    prefetchMode.current = "normal";
    abrTrace.current.endAttachment("detach", "cancelled", performance.now());
    publishAbr();
    measured.current = null;
    setCurrentRendition(null); setNetworkLimited(false);
  }, [publishAbr]);
  const throughputKbps = useCallback(() => throughput.current.kbps, []);
  const dismissNetworkNotice = useCallback(() => { measured.current?.notice.dismiss(); setNetworkLimited(false); setBudgetNoticeKind(null); }, []);
  const controls = useMemo(() => ({ evaluate, configure, levelSwitched, fragmentLoading, fragmentEmergencyAborted, fragmentLoaded, fragmentBuffered, fragmentChanged,
    detach, throughputKbps, dismissNetworkNotice, reset, interrupt }),
    [evaluate, configure, levelSwitched, fragmentLoading, fragmentEmergencyAborted, fragmentLoaded, fragmentBuffered, fragmentChanged,
      detach, throughputKbps, dismissNetworkNotice, reset, interrupt]);
  // Presentation changes must not replace the lifecycle controller identity:
  // WatchPage uses that identity for request/effect ownership.
  return [controls, currentRendition, networkLimited, budgetNoticeKind] as const;
}
