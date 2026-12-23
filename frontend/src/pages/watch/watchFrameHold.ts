import { useEffect, useState } from "react";
import "./watchFrameHold.css";

type PendingFrame = { target: number; beganAt: number; waitsForSource: boolean; oldSource: string };
type Frame = { time: number; presentedAt: number; ready: boolean; source: string; seeking: boolean };

export function acceptsReplacementFrame(pending: PendingFrame, frame: Frame): boolean {
  return frame.ready && !frame.seeking && frame.presentedAt >= pending.beganAt
    && (!pending.waitsForSource || frame.source !== pending.oldSource)
    && Math.abs(frame.time - pending.target) <= 0.75;
}

/** Snapshot once per transition. Inputs and subtitles stay above the snapshot. */
function createWatchFrameHold() {
  let canvas: HTMLCanvasElement | null = null;
  let pending: PendingFrame | null = null;
  let timeout: ReturnType<typeof setTimeout> | undefined;
  const clear = () => {
    clearTimeout(timeout);
    pending = null;
    if (canvas) canvas.hidden = true;
  };

  return {
    bind: (node: HTMLCanvasElement | null) => {
      if (!node) clear();
      canvas = node;
    },
    begin: (video: HTMLVideoElement | null, target: number, waitsForSource = false) => {
      if (!video || !canvas || !Number.isFinite(target)) return;
      if (canvas.hidden) {
        if (video.readyState < 2 || !video.videoWidth || !video.videoHeight) return;
        const scale = Math.min(1, 960 / video.videoWidth, 540 / video.videoHeight);
        canvas.width = Math.max(1, Math.round(video.videoWidth * scale));
        canvas.height = Math.max(1, Math.round(video.videoHeight * scale));
        const context = canvas.getContext("2d");
        if (!context) return;
        try { context.drawImage(video, 0, 0, canvas.width, canvas.height); } catch { return; }
        canvas.hidden = false;
      }
      pending = { target, beganAt: performance.now(), waitsForSource, oldSource: video.currentSrc };
      clearTimeout(timeout);
      timeout = setTimeout(clear, 30_000);
    },
    sourceLoaded: () => {
      if (pending?.waitsForSource) pending.waitsForSource = false;
    },
    presented: (video: HTMLVideoElement, time: number, presentedAt: number) => {
      if (!pending) return;
      const frame = { time, presentedAt, ready: video.readyState >= 2 && video.videoWidth > 0,
        source: video.currentSrc, seeking: video.seeking };
      if (acceptsReplacementFrame(pending, frame)) clear();
    },
    clear,
  };
}

export function useWatchFrameHold(episodeIdentity: string, error: string) {
  const [hold] = useState(createWatchFrameHold);
  useEffect(() => {
    if (error) hold.clear();
    return hold.clear;
  }, [episodeIdentity, error, hold]);
  return hold;
}
