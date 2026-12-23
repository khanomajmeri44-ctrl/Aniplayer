import { useEffect, useRef, type RefObject } from "react";
import { PlaybackSeek, type PlaybackSeekPorts } from "../../lib/playbackSeek";

export function useWatchPlaybackSeek(video: HTMLVideoElement | null, identity: string, ports: PlaybackSeekPorts, ownerRef: RefObject<PlaybackSeek | null>) {
  const latest = useRef(ports);
  useEffect(() => { latest.current = ports; });
  useEffect(() => {
    // Narrow, live ports keep event callbacks current without resetting a seek
    // on every position render. The ownerRef has one lifetime per mounted page.
    const proxy = Object.fromEntries(Object.keys(latest.current).map(key => [key,
      (...args: unknown[]) => (latest.current[key as keyof PlaybackSeekPorts] as (...args: unknown[]) => unknown)(...args),
    ])) as PlaybackSeekPorts;
    ownerRef.current = new PlaybackSeek(proxy);
    return () => { ownerRef.current?.cancel("unmount"); ownerRef.current = null; };
  }, [ownerRef]);
  useEffect(() => {
    ownerRef.current?.cancel("identity");
    return () => ownerRef.current?.cancel("identity");
  }, [identity, ownerRef]);
  useEffect(() => {
    if (!video) return;
    const ready = () => { if (video.paused) ownerRef.current?.recheck(); };
    const interrupted = () => {
      if (!latest.current.intent()) ownerRef.current?.cancel("pause");
    };
    video.addEventListener("pause", interrupted);
    for (const event of ["seeked", "loadeddata", "canplay", "progress"]) video.addEventListener(event, ready);
    return () => {
      video.removeEventListener("pause", interrupted);
      for (const event of ["seeked", "loadeddata", "canplay", "progress"]) video.removeEventListener(event, ready);
    };
  }, [ownerRef, video]);
  return {
    seek: (value: number, resume = true) => ownerRef.current?.seek(value, resume) ?? Promise.resolve(),
    phase: <T extends string>(fallback: T) => ownerRef.current?.phase(fallback) ?? fallback,
    waiting: () => ownerRef.current?.recheck() ?? false,
    cancel: () => ownerRef.current?.cancel(),
  };
}
