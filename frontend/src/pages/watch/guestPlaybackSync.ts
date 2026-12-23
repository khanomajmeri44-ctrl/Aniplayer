import type { RefObject } from "react";
import { tNow } from "../../i18n";
import type { WatchRoomState } from "../../lib/watchRoomMedia";
import type { WatchRoomSync } from "../../lib/watchRoomSync";
import { bufferedAheadSeconds } from "../../lib/playbackPolicy";
import { videoBufferedAhead } from "../../lib/prebufferGate";
import { playerMetrics } from "../../lib/playerMetrics";
import {
  boundedPlaybackPosition, computeGuestPlaybackRate, deferGuestCorrection, expectedRoomPosition, guestResumePhase,
  needsRoomCorrection, planGuestTranscodeCorrection, resumeGuestPlayback,
  type GuestCorrectionWindow, type GuestHostBufferGrace, type GuestSeekIntent, type GuestStartupGate,
} from "../../lib/watchRoom";
import { canAlignRoomBuffer } from "./coordinatedRoomMedia";

const hostBufferingNotice = () => tNow("watch.room.hostBuffering");
const hostPausedNotice = () => tNow("watch.room.hostPaused");
const syncingHostNotice = () => tNow("watch.room.syncingHost");
const resumingSyncNotice = () => tNow("watch.room.resumingSync");

export interface GuestPlaybackPorts {
  roomCoordinator: Pick<WatchRoomSync, "holding" | "supported">;
  roomRoleRef: RefObject<"host" | "guest" | null>;
  roomHostStateRef: RefObject<WatchRoomState | null>;
  guestStartupGateRef: RefObject<GuestStartupGate>;
  guestSeekIntentRef: RefObject<GuestSeekIntent>;
  guestCorrectionWindowRef: RefObject<GuestCorrectionWindow>;
  guestHostBufferGraceRef: RefObject<GuestHostBufferGrace>;
  guestLocallyStarvedRef: RefObject<boolean>;
  loadingRef: RefObject<boolean>;
  videoRef: RefObject<HTMLVideoElement | null>;
  metaDurationRef: RefObject<number>;
  sourceStartRef: RefObject<number>;
  playbackIntentRef: RefObject<boolean>;
  bufferGateTimerRef: RefObject<number | null>;
  bufferGateWaitStartRef: RefObject<number>;
  transcodedUntilRef: RefObject<number>;
  transcodeAttemptRef: RefObject<number>;
  requestPending(): boolean;
  hasTranscode(): boolean;
  started(): boolean;
  rebuild(target: number, directFailed: boolean, signal: AbortSignal): Promise<boolean>;
  updatePlaybackIntent: (intent: boolean) => void;
  onPositioned: (position: number) => void;
  setCurrent: (position: number) => void;
  setSpeed: (rate: number) => void;
  setRoomWaiting: (message: string) => void;
  scheduleResume(phase: ReturnType<typeof guestResumePhase>, ready: () => void): void;
}

/**
 * One guest correction at a time. Keep only the latest heartbeat while rebuilding.
 * A room change, coordinated prepare or unmount invalidates the entire operation,
 * including its queued heartbeat and any delayed resume notification.
 */
export class GuestPlaybackSync {
  private ports?: GuestPlaybackPorts;
  private recoveryAt = 0;
  private active?: AbortController;
  private pending?: { state: WatchRoomState; force: boolean };
  private timer: number | null = null;

  bind(ports: GuestPlaybackPorts) { this.ports = ports; }

  cancel() {
    this.ports?.guestStartupGateRef.current.discard();
    const previous = this.active;
    this.active = undefined;
    this.syncing = false;
    this.pending = undefined;
    this.recoveryAt = 0;
    if (this.timer !== null) window.clearTimeout(this.timer);
    this.timer = null;
    previous?.abort();
  }

  private current(ports: GuestPlaybackPorts, video: HTMLVideoElement, signal: AbortSignal) {
    return !signal.aborted && this.active?.signal === signal && !ports.roomCoordinator.holding
      && ports.roomRoleRef.current === "guest" && ports.videoRef.current === video;
  }

  private syncing = false;

  sourceReady() {
    const ports = this.ports;
    if (!ports) return;
    const state = ports.guestStartupGateRef.current.release();
    if (!state || this.syncing) return;
    this.pending = { state: ports.roomHostStateRef.current ?? state, force: false };
    this.flush(ports);
  }

  async receive(rawState: WatchRoomState, force = false) {
    const ports = this.ports;
    if (!ports || ports.roomRoleRef.current !== "guest" || ports.roomCoordinator.holding) return;
    if (ports.guestStartupGateRef.current.defer(rawState)) {
      ports.roomHostStateRef.current = rawState;
      playerMetrics().record("room_startup_wait", rawState.position);
      return;
    }
    if (this.syncing || (ports.loadingRef.current && !force)) {
      this.pending = { state: rawState, force: force || Boolean(this.pending?.force) };
      return;
    }
    if (this.timer !== null) window.clearTimeout(this.timer);
    this.timer = null;
    this.pending = undefined;
    const controller = new AbortController();
    this.active = controller;
    this.syncing = true;
    try {
      await this.apply(ports, rawState, force, controller.signal);
    } finally {
      if (this.active === controller) {
        this.syncing = false;
        this.flush(ports);
      }
    }
  }

  private flush(ports: GuestPlaybackPorts) {
    const pending = this.pending;
    this.pending = undefined;
    if (!pending || ports.roomRoleRef.current !== "guest") return;
    if (this.timer !== null) window.clearTimeout(this.timer);
    const attempt = ports.transcodeAttemptRef.current;
    this.timer = window.setTimeout(() => {
      this.timer = null;
      if (attempt === ports.transcodeAttemptRef.current) void this.receive(pending.state, pending.force);
    }, 0);
  }

  private async apply(ports: GuestPlaybackPorts, rawState: WatchRoomState, force: boolean, signal: AbortSignal) {
    const {
      roomHostStateRef, guestSeekIntentRef, videoRef, metaDurationRef, guestHostBufferGraceRef,
      sourceStartRef, guestCorrectionWindowRef, setRoomWaiting, setCurrent, playbackIntentRef,
      updatePlaybackIntent, bufferGateTimerRef, bufferGateWaitStartRef, setSpeed, roomCoordinator,
      transcodedUntilRef,
    } = ports;
    const state = rawState;
    const previousHostState = roomHostStateRef.current;
    const seekIntent = guestSeekIntentRef.current.observe(state);
    const hostJump = seekIntent !== null;
    roomHostStateRef.current = state;
    const video = videoRef.current;
    if (!video) return;
    const target = boundedPlaybackPosition(expectedRoomPosition(state), metaDurationRef.current || rawState.duration);
    if (guestHostBufferGraceRef.current.hold(state, previousHostState, {
      now: performance.now(), paused: video.paused || video.seeking, ahead: videoBufferedAhead(video),
      drift: target - sourceStartRef.current - video.currentTime, force: force || hostJump,
    })) return;
    if (rawState.buffering) {
      guestCorrectionWindowRef.current.reset();
      if (!video.paused) video.pause();
      setRoomWaiting(hostBufferingNotice());
      setCurrent(target);
      return;
    }
    if (!rawState.playing) {
      guestCorrectionWindowRef.current.reset();
      if (!video.paused) video.pause();
      setRoomWaiting(hostPausedNotice());
      setCurrent(target);
      const localTarget = target - sourceStartRef.current;
      if (Math.abs(video.currentTime - localTarget) > 0.25 && localTarget >= 0
        && Number.isFinite(video.duration) && localTarget <= video.duration) {
        video.currentTime = localTarget;
        ports.onPositioned(target);
      }
      return;
    }
    // 客人首次从房间列表加入、或房主换集后客人被导航到新集时, URL 不带
    // autoplay, 本地意图会是 false, 缓冲门槛会一直拒绝播放。房主正在播放
    // 就是权威意图; 客人没有独立的播放/暂停权, 这里必须对齐为 true。
    if (!playbackIntentRef.current) updatePlaybackIntent(true);

    if (guestCorrectionWindowRef.current.defer(state, {
      now: Date.now(), time: sourceStartRef.current + video.currentTime,
      frames: video.getVideoPlaybackQuality?.().totalVideoFrames ?? 0,
      paused: video.paused, seeking: video.seeking, force: force || hostJump,
    })) {
      playerMetrics().record("room_correction_hold", target, "waiting-for-real-progress");
      // The hold suppresses repeated seeks, not admission to the buffer gate.
      // A native seek can settle without another canplay event.
      this.resume(ports, video, signal);
      return;
    }
    if (deferGuestCorrection({ state, previous: previousHostState,
      pendingGate: bufferGateTimerRef.current !== null, force: force || hostJump,
      gateWaitMs: Date.now() - bufferGateWaitStartRef.current, nowSeconds: Date.now() / 1000 })) {
      playerMetrics().record("room_buffer_hold", target, "keep-current-source");
      return;
    }
    setSpeed(rawState.playback_rate);
    const localPosition = sourceStartRef.current + (video.currentTime || 0);
    const drift = target - localPosition;
    video.playbackRate = force ? rawState.playback_rate : computeGuestPlaybackRate(rawState.playback_rate, drift);
    const canCorrect = !video.seeking && !ports.requestPending();
    const bufferedAlignment = roomCoordinator.supported && canAlignRoomBuffer(video, target - sourceStartRef.current, state.playback_rate);
    if (force || hostJump || bufferedAlignment || (canCorrect && needsRoomCorrection(localPosition, state, Date.now() / 1000, 5))) {
      const now = Date.now();
      if (now - this.recoveryAt < (force ? 1_200 : 700)) {
        playerMetrics().record("room_sync_cooldown", Number((target - localPosition).toFixed(1)), `force=${force}`);
        return;
      }
      this.recoveryAt = now;
      setRoomWaiting(syncingHostNotice());
      const localTarget = target - sourceStartRef.current;
      // 弱网访客长期无缓冲且直传源跟不上时，让所选模式的转码接管，
      // 而不是在直传上反复 seek 放大重建开销。
      const directSourceFailing = !ports.hasTranscode()
        && video.readyState < HTMLMediaElement.HAVE_FUTURE_DATA
        && bufferedAheadSeconds(video.buffered, video.currentTime || 0) < 1;
      const buffered: Array<[number, number]> = Array.from({ length: video.buffered.length }, (_, index): [number, number] =>
        [video.buffered.start(index), video.buffered.end(index)]);
      const plan = ports.hasTranscode()
        ? planGuestTranscodeCorrection({ current: video.currentTime || 0, target: localTarget, buffered, hostJump, force })
        : (localTarget < 0 || (Number.isFinite(video.duration) && localTarget > video.duration) || directSourceFailing)
          ? { kind: "rebuild" as const }
          : { kind: "seek" as const, position: localTarget };
      playerMetrics().record("room_correction_plan", target, JSON.stringify({
        ...plan, hostJump, force, current: localPosition, sourceStart: sourceStartRef.current,
        duration: video.duration, frontier: transcodedUntilRef.current, buffered,
      }));
      try {
        if (plan.kind === "rebuild") {
          playerMetrics().record("room_rebuild", target, `directFailing=${directSourceFailing} hostJump=${hostJump} force=${force}`);
          const attached = await ports.rebuild(target, directSourceFailing, signal);
          if (!attached || !this.current(ports, video, signal) || this.pending) return;
        } else if (plan.kind === "seek") {
          video.currentTime = plan.position;
          ports.onPositioned(sourceStartRef.current + plan.position);
          playerMetrics().record("room_native_seek", sourceStartRef.current + plan.position,
            `target=${target.toFixed(2)} drift=${drift.toFixed(2)} buffered-catchup=${Boolean(ports.hasTranscode())}`);
        } else {
          playerMetrics().record("room_catchup_wait", target, "keep-growing-source");
        }
        // Waiting for more buffer did not perform a correction. Let the next
        // heartbeat use new fragments without starting another 15s hold.
        if (plan.kind !== "continue") {
          guestSeekIntentRef.current.acknowledge(seekIntent);
          guestCorrectionWindowRef.current.begin(state, Date.now(), sourceStartRef.current + video.currentTime,
            video.getVideoPlaybackQuality?.().totalVideoFrames ?? 0);
        }
      } catch (reason) {
        if (!this.current(ports, video, signal)) return;
        setRoomWaiting(reason instanceof Error ? reason.message : String(reason));
        return;
      }
    }
    this.resume(ports, video, signal);
  }

  private resume(ports: GuestPlaybackPorts, video: HTMLVideoElement, signal: AbortSignal) {
    const { bufferGateTimerRef, guestLocallyStarvedRef, setRoomWaiting } = ports;
    try {
      const resumePhase = guestResumePhase({
        started: ports.started(),
        ahead: videoBufferedAhead(video),
        locallyStarved: guestLocallyStarvedRef.current,
      });
      resumeGuestPlayback(video, bufferGateTimerRef.current !== null,
        () => ports.scheduleResume(resumePhase, () => { if (this.current(ports, video, signal)) setRoomWaiting(""); }),
        () => setRoomWaiting(""));
    } catch {
      setRoomWaiting(resumingSyncNotice());
    }
  }
}
