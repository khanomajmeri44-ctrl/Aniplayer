import { useCallback, useEffect, useRef, useState } from "react";
import { tNow } from "../../i18n";
import { api } from "../../lib/api";
import { playerMetrics } from "../../lib/playerMetrics";
import { activateSelectedSubtitleTrack, subtitleTrackLoadState } from "../../lib/subtitleMode";

type Props = {
  url: string | null;
  generation: number;
  video: HTMLVideoElement | null;
  onLoading: (loading: boolean) => void;
  onErrorText: (message: string) => void;
  onFailed: () => void;
};

/** A pending default text track can pin Chromium's media clock at zero even
 * while decoded frames advance. Fetch the entire VTT outside that readiness
 * gate, then attach an owned, already complete Blob. */
export function PreparedSubtitleTrack(props: Props) {
  const { url, video, onLoading, onErrorText } = props;
  useEffect(() => {
    if (url) return;
    onLoading(false);
    onErrorText("");
    if (video) activateSelectedSubtitleTrack(video.textTracks, undefined, false);
  }, [url, video, onLoading, onErrorText]);
  // Re-selecting a previously disabled URL must create a fresh owner: an old
  // component's revoked Blob must never be rendered while new bytes are pending.
  return url ? <SubtitleRequest key={url} {...props} url={url} /> : null;
}

function SubtitleRequest({ url, generation, video, onLoading, onErrorText, onFailed }: Omit<Props, "url"> & { url: string }) {
  const elementRef = useRef<HTMLTrackElement>(null);
  const failureRef = useRef(onFailed);
  useEffect(() => { failureRef.current = onFailed; }, [onFailed]);
  const [prepared, setPrepared] = useState<{ source: string; blob: string } | null>(null);
  const loadedKeyRef = useRef<string | null>(null);
  const failedKeyRef = useRef<string | null>(null);
  const readyUrl = prepared?.source === url ? prepared.blob : null;
  useEffect(() => {
    onLoading(Boolean(url));
    onErrorText("");
    if (!url) return;
    const controller = new AbortController();
    let live = true;
    let ownedUrl: string | null = null;
    // The server's full-track extraction budget can be up to 180 seconds.
    // Keep waiting work bounded without interrupting the video media element.
    const timer = window.setTimeout(() => controller.abort(), 185_000);
    void api<string>(url, { signal: controller.signal }).then(text => {
      if (!live) return;
      if (typeof text !== "string" || !/^\uFEFF?WEBVTT(?:\s|$)/.test(text)) throw new Error("字幕文件无效");
      ownedUrl = URL.createObjectURL(new Blob([text], { type: "text/vtt" }));
      setPrepared({ source: url, blob: ownedUrl });
    }).catch(() => {
      if (!live) return;
      onLoading(false);
      onErrorText(tNow("watch.subtrack.loadFailed"));
      failureRef.current();
    }).finally(() => window.clearTimeout(timer));
    return () => {
      live = false;
      controller.abort();
      window.clearTimeout(timer);
      if (ownedUrl) URL.revokeObjectURL(ownedUrl);
    };
  }, [url, onLoading, onErrorText]);

  const activate = useCallback(() => {
    if (video) activateSelectedSubtitleTrack(video.textTracks, elementRef.current?.track, Boolean(readyUrl));
  }, [video, readyUrl]);
  const loaded = useCallback(() => {
    activate();
    const key = `${readyUrl}:${generation}`;
    if (loadedKeyRef.current !== key) playerMetrics().record("subtitle_track_loaded");
    loadedKeyRef.current = key;
    onLoading(false);
    onErrorText("");
  }, [activate, readyUrl, generation, onLoading, onErrorText]);
  const failedTrack = useCallback(() => {
    const key = `${readyUrl}:${generation}`;
    if (failedKeyRef.current === key) return;
    failedKeyRef.current = key;
    onLoading(false);
    failureRef.current();
  }, [readyUrl, generation, onLoading]);
  useEffect(() => {
    const element = elementRef.current;
    if (!element) return;
    // Track load/error events do not bubble. Own native listeners explicitly;
    // the poll below also covers a cached Blob settling before this effect.
    element.addEventListener("load", loaded);
    element.addEventListener("error", failedTrack);
    return () => {
      element.removeEventListener("load", loaded);
      element.removeEventListener("error", failedTrack);
    };
  }, [readyUrl, generation, loaded, failedTrack]);
  useEffect(() => {
    if (!video) return;
    let frame = 0;
    const restore = () => {
      window.cancelAnimationFrame(frame);
      frame = window.requestAnimationFrame(activate);
    };
    const events = ["loadstart", "loadedmetadata", "loadeddata", "canplay"];
    restore();
    events.forEach(event => video.addEventListener(event, restore));
    return () => {
      window.cancelAnimationFrame(frame);
      events.forEach(event => video.removeEventListener(event, restore));
    };
  }, [activate, video]);
  useEffect(() => {
    if (!readyUrl) { activate(); return; }
    const startedAt = Date.now();
    let timer = 0;
    const settle = () => {
      const element = elementRef.current;
      const state = element?.getAttribute("src") === readyUrl
        ? subtitleTrackLoadState(element.readyState, Boolean(element.track?.cues)) : "pending";
      if (state === "loaded") { loaded(); return; }
      if (state === "failed") { failedTrack(); return; }
      if (Date.now() - startedAt >= 30_000) {
        onLoading(false);
        onErrorText(tNow("watch.subtrack.loadTimeout"));
        return;
      }
      timer = window.setTimeout(settle, 200);
    };
    const frame = window.requestAnimationFrame(() => { activate(); settle(); });
    return () => { window.cancelAnimationFrame(frame); window.clearTimeout(timer); };
  }, [activate, loaded, failedTrack, readyUrl, generation, onLoading, onErrorText]);

  if (!readyUrl) return null;
  return <track ref={elementRef} key={`${readyUrl}:${generation}`} kind="subtitles" src={readyUrl} srcLang="zh" label={tNow("watch.subtrack.label")} default />;
}
