import type { MutableRefObject } from "react";
import type { WatchRoomState } from "../../types";
import { boundedPlaybackPosition, type GuestCorrectionWindow, type GuestDirectStallRecovery, type GuestSeekIntent } from "../../lib/watchRoom";
import type { RoomSyncCommand, WatchRoomSync } from "../../lib/watchRoomSync";
import { alignLateRoomStart, coordinatedRoomReady, prepareCoordinatedRoomMedia } from "./coordinatedRoomMedia";
import { tNow } from "../../i18n";

export type RoomMediaSnapshot = {
  video: HTMLVideoElement | null;
  sourceStart: number;
  duration: number;
  hls: boolean;
  preparing: boolean;
  transcodedUntil: number;
  weak: boolean;
};

export type RoomCoordinatorDeps = {
  roomCoordinator: WatchRoomSync;
  readRoomMedia: () => RoomMediaSnapshot;
  videoRef: MutableRefObject<HTMLVideoElement | null>;
  sourceStartRef: MutableRefObject<number>;
  metaDurationRef: MutableRefObject<number>;
  roomRoleRef: MutableRefObject<"host" | "guest" | null>;
  roomHostStateRef: MutableRefObject<WatchRoomState | null>;
  roomStartupUntilRef: MutableRefObject<number>;
  cancelGuestSync: () => void;
  playbackIntentRef: MutableRefObject<boolean>;
  guestSeekIntentRef: MutableRefObject<GuestSeekIntent>;
  guestCorrectionWindowRef: MutableRefObject<GuestCorrectionWindow>;
  guestLocallyStarvedRef: MutableRefObject<boolean>;
  cancelBufferedAutoplay: () => void;
  cancelManualPreparation: () => void;
  cancelPlaybackSeek: () => void;
  rebuildMedia: (position: number, signal: AbortSignal) => Promise<boolean>;
  onPositioned: (position: number) => void;
  updatePlaybackIntent: (intent: boolean) => void;
  setRoomWaiting: (message: string) => void;
  setSpeed: (rate: number) => void;
  scheduleResume: () => void;
};

/** Bind the WatchRoomSync barrier ports cleanly outside WatchPage so prepare,
 * late-start alignment, and cancellation stay isolated and testable. */
export function bindWatchRoomCoordinator(deps: RoomCoordinatorDeps): void {
  const { roomCoordinator, readRoomMedia } = deps;
  roomCoordinator.bind({
    readyNow: command => coordinatedRoomReady(command, readRoomMedia()),
    prepare: (command, signal) => {
      deps.roomStartupUntilRef.current = 0;
      deps.cancelGuestSync();
      deps.cancelBufferedAutoplay();
      deps.cancelManualPreparation();
      deps.cancelPlaybackSeek();
      const video = deps.videoRef.current;
      if (video) {
        video.pause();
        video.preload = "auto";
      }
      deps.updatePlaybackIntent(command.playing);
      deps.setRoomWaiting(tNow("watch.roomCoordinator.preparing"));
      return prepareCoordinatedRoomMedia(command, signal, {
        read: readRoomMedia,
        rebuild: deps.rebuildMedia,
        positioned: deps.onPositioned,
      });
    },
    apply: command => {
      deps.roomStartupUntilRef.current = 0;
      const video = deps.videoRef.current;
      if (!video) return;
      const liveAbsolute = boundedPlaybackPosition(roomCoordinator.positionNow(command), deps.metaDurationRef.current);
      if (command.playing && command.phase === "start") {
        alignLateRoomStart(video, liveAbsolute - deps.sourceStartRef.current, command.playback_rate);
      }
      if (deps.roomRoleRef.current === "guest") {
        deps.guestLocallyStarvedRef.current = false;
        deps.roomHostStateRef.current = {
          type: "state",
          position: liveAbsolute,
          duration: deps.metaDurationRef.current,
          playing: command.playing,
          buffering: false,
          playback_rate: command.playback_rate,
          server_time: Date.now() / 1000,
        };
        deps.guestSeekIntentRef.current.reset();
        deps.guestCorrectionWindowRef.current.begin(
          deps.roomHostStateRef.current,
          Date.now(),
          deps.sourceStartRef.current + video.currentTime,
          video.getVideoPlaybackQuality?.().totalVideoFrames ?? 0,
        );
      }
      deps.updatePlaybackIntent(command.playing);
      video.playbackRate = command.playback_rate;
      deps.setSpeed(command.playback_rate);
      deps.setRoomWaiting("");
      if (!command.playing) {
        video.pause();
        return;
      }
      void video.play().catch(() => {
        if (deps.videoRef.current === video && deps.playbackIntentRef.current && !roomCoordinator.holding) {
          deps.scheduleResume();
        }
      });
    },
    canceled: (command: RoomSyncCommand | null) => {
      deps.roomStartupUntilRef.current = 0;
      deps.setRoomWaiting(command ? tNow("watch.roomCoordinator.notReady") : "");
      deps.updatePlaybackIntent(false);
    },
  });
}

export function handleGuestBufferingNotice(params: {
  video: HTMLVideoElement;
  notice: string;
  videoRef: MutableRefObject<HTMLVideoElement | null>;
  roomRoleRef: MutableRefObject<"host" | "guest" | null>;
  roomHostStateRef: MutableRefObject<WatchRoomState | null>;
  sourceIsHlsRef: MutableRefObject<boolean>;
  hasActiveTranscode: () => boolean;
  loadingRef: MutableRefObject<boolean>;
  playbackIntentRef: MutableRefObject<boolean>;
  guestLocallyStarvedRef: MutableRefObject<boolean>;
  guestDirectStallRef: MutableRefObject<GuestDirectStallRecovery>;
  setRoomWaiting: (message: string) => void;
  forceSync: (state: WatchRoomState) => void;
}): void {
  const hostState = params.roomHostStateRef.current;
  if (params.roomRoleRef.current !== "guest" || !hostState?.playing || hostState.buffering) return;
  params.guestLocallyStarvedRef.current = true;
  params.setRoomWaiting(params.notice);
  const direct = () => params.videoRef.current === params.video
    && params.roomRoleRef.current === "guest"
    && !params.sourceIsHlsRef.current
    && !params.hasActiveTranscode()
    && !params.loadingRef.current
    && params.playbackIntentRef.current
    && Boolean(params.roomHostStateRef.current?.playing)
    && !params.roomHostStateRef.current?.buffering;
  if (direct()) {
    params.guestDirectStallRef.current.schedule(params.video, direct, () => {
      const state = params.roomHostStateRef.current;
      if (state) params.forceSync(state);
    });
  }
}
