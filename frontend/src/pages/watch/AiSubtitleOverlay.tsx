import { useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { api } from "../../lib/api";
import { activeAiSubtitleCues, parseAiSubtitleVtt, type AiSubtitleCue } from "../../lib/aiSubtitleVtt";
import { playerMetrics } from "../../lib/playerMetrics";
import { activateSelectedSubtitleTrack } from "../../lib/subtitleMode";
import type { SubtitleStyleSettings } from "../../types";
import { AiSubtitleStage } from "../../components/AiSubtitleStage";
import { tNow } from "../../i18n";

type VideoFrameRect = {
  left: number;
  top: number;
  width: number;
  height: number;
};

function computeVideoFrameRect(video: HTMLVideoElement): VideoFrameRect | null {
  const boxWidth = video.clientWidth;
  const boxHeight = video.clientHeight;
  if (boxWidth <= 0 || boxHeight <= 0) return null;
  const vw = video.videoWidth || 16;
  const vh = video.videoHeight || 9;
  const videoAspect = vw / vh;
  const boxAspect = boxWidth / boxHeight;
  let width: number;
  let height: number;
  if (boxAspect > videoAspect) {
    height = boxHeight;
    width = boxHeight * videoAspect;
  } else {
    width = boxWidth;
    height = boxWidth / videoAspect;
  }
  return {
    left: (boxWidth - width) / 2,
    top: (boxHeight - height) / 2,
    width,
    height,
  };
}

export function AiSubtitleOverlay({
  url,
  generation,
  video,
  offset,
  style,
  customFontFamily,
  onLoading,
  onErrorText,
  onFailed,
}: {
  url: string | null;
  generation: number;
  video: HTMLVideoElement | null;
  offset: number;
  style: SubtitleStyleSettings;
  customFontFamily?: string;
  onLoading: (loading: boolean) => void;
  onErrorText: (message: string) => void;
  onFailed: () => void;
}) {
  const [cues, setCues] = useState<AiSubtitleCue[]>([]);
  const [nowSec, setNowSec] = useState(0);
  const [frameRect, setFrameRect] = useState<VideoFrameRect | null>(null);
  const failureRef = useRef(onFailed);
  useEffect(() => { failureRef.current = onFailed; }, [onFailed]);

  // Disable any lingering native <track> cues when AI overlay takes over.
  useEffect(() => {
    if (video) activateSelectedSubtitleTrack(video.textTracks, undefined, false);
  }, [video, url]);

  useEffect(() => {
    if (!url) {
      setCues([]);
      onLoading(false);
      onErrorText("");
      return;
    }
    onLoading(true);
    onErrorText("");
    const controller = new AbortController();
    let live = true;
    const timer = window.setTimeout(() => controller.abort(), 185_000);
    void api<string>(url, { signal: controller.signal })
      .then((text) => {
        if (!live) return;
        if (typeof text !== "string" || !/^\uFEFF?WEBVTT(?:\s|$)/.test(text)) {
          throw new Error(tNow("watch.aiSubtitle.invalidFile"));
        }
        setCues(parseAiSubtitleVtt(text));
        playerMetrics().record("subtitle_track_loaded");
        onLoading(false);
        onErrorText("");
      })
      .catch(() => {
        if (!live) return;
        setCues([]);
        onLoading(false);
        onErrorText(tNow("watch.subtrack.loadFailed"));
        failureRef.current();
      })
      .finally(() => window.clearTimeout(timer));

    return () => {
      live = false;
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [url, generation, onLoading, onErrorText]);

  // Track exact rendered video frame rect (letterbox-aware) so subtitles match 16:9 preview 1:1.
  useEffect(() => {
    if (!video) {
      setFrameRect(null);
      return;
    }
    const updateRect = () => setFrameRect(computeVideoFrameRect(video));
    updateRect();
    video.addEventListener("loadedmetadata", updateRect);
    video.addEventListener("resize", updateRect);
    let observer: ResizeObserver | null = null;
    if (typeof ResizeObserver !== "undefined") {
      observer = new ResizeObserver(updateRect);
      observer.observe(video);
    }
    window.addEventListener("resize", updateRect);
    return () => {
      video.removeEventListener("loadedmetadata", updateRect);
      video.removeEventListener("resize", updateRect);
      window.removeEventListener("resize", updateRect);
      observer?.disconnect();
    };
  }, [video]);

  // Frame-accurate playback clock tracking with client-side offset support.
  useEffect(() => {
    if (!video || cues.length === 0) return;
    let raf = 0;
    const sync = () => {
      setNowSec(video.currentTime);
      if (!video.paused && !video.ended) {
        raf = window.requestAnimationFrame(sync);
      }
    };
    const onPlay = () => {
      window.cancelAnimationFrame(raf);
      raf = window.requestAnimationFrame(sync);
    };
    const onStop = () => {
      window.cancelAnimationFrame(raf);
      setNowSec(video.currentTime);
    };
    sync();
    video.addEventListener("timeupdate", onStop);
    video.addEventListener("seeked", onStop);
    video.addEventListener("play", onPlay);
    video.addEventListener("pause", onStop);
    video.addEventListener("ended", onStop);
    return () => {
      window.cancelAnimationFrame(raf);
      video.removeEventListener("timeupdate", onStop);
      video.removeEventListener("seeked", onStop);
      video.removeEventListener("play", onPlay);
      video.removeEventListener("pause", onStop);
      video.removeEventListener("ended", onStop);
    };
  }, [video, cues.length]);

  const effectiveTime = nowSec - (Number.isFinite(offset) ? offset : 0);
  const activeCues = useMemo(() => activeAiSubtitleCues(cues, effectiveTime), [cues, effectiveTime]);

  if (!url || activeCues.length === 0) return null;

  const wrapperStyle: CSSProperties = frameRect
    ? {
      position: "absolute",
      left: `${frameRect.left}px`,
      top: `${frameRect.top}px`,
      width: `${frameRect.width}px`,
      height: `${frameRect.height}px`,
      pointerEvents: "none",
      zIndex: 4,
    }
    : {
      position: "absolute",
      inset: 0,
      pointerEvents: "none",
      zIndex: 4,
    };

  return (
    <div className="ani-ai-sub-video-frame" style={wrapperStyle}>
      <AiSubtitleStage
        cues={activeCues}
        style={style}
        customFontFamily={customFontFamily}
        stageHeightOverride={frameRect?.height}
      />
    </div>
  );
}
