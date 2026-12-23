import { useCallback, useMemo, useRef, useState } from "react";
import type { PlaybackAudioTrack, VideoMeta } from "./videoTypes";

type Choice = { episodeKey: string; identity: string; sourceId?: string; track: PlaybackAudioTrack; canCopy: boolean };

const aliases: Record<string, string> = {
  jpn: "ja", eng: "en", chi: "zh", zho: "zh", kor: "ko", fre: "fr", fra: "fr",
  ger: "de", deu: "de", spa: "es", por: "pt", rus: "ru",
};

function languageOf(track: PlaybackAudioTrack) {
  const language = track.language.trim().toLowerCase();
  return language === "und" ? "" : aliases[language] ?? language;
}

export function matchingAudioTrack(previous: PlaybackAudioTrack, tracks: PlaybackAudioTrack[]): PlaybackAudioTrack | null {
  const language = languageOf(previous);
  const title = previous.title.trim().toLowerCase();
  if (!title && !language) return null;
  const matches = tracks.filter(track =>
    languageOf(track) === language && (!title || track.title.trim().toLowerCase() === title));
  return matches.length === 1 ? matches[0] : null;
}

export function useWatchAudioTrack() {
  const desired = useRef<Choice | null>(null);
  const [attached, setAttached] = useState<{ identity: string; stream: number } | null>(null);

  const select = useCallback((episodeKey: string, identity: string, track: PlaybackAudioTrack | null, file: VideoMeta["file"]) => {
    desired.current = track ? {
      episodeKey, identity, sourceId: file.source_id, track,
      canCopy: file.codec_name === "h264" && file.pix_fmt === "yuv420p" && track.codec === "aac" && Number(file.height) > 0,
    } : null;
    return desired.current;
  }, []);

  const load = useCallback((episodeKey: string, identity: string, file: VideoMeta["file"], enabled: boolean) => {
    const previous = desired.current;
    const tracks = file.audio_tracks ?? [];
    const track = !enabled || previous?.episodeKey !== episodeKey ? null
      : previous.identity === identity && previous.sourceId === file.source_id
        ? tracks.find(item => item.stream_index === previous.track.stream_index) ?? null
        : matchingAudioTrack(previous.track, tracks);
    return select(episodeKey, identity, track, file);
  }, [select]);

  const read = useCallback((identity: string) => desired.current?.identity === identity ? desired.current : null, []);
  const activate = useCallback((identity: string, stream: number | undefined) => {
    setAttached(previous => stream === undefined
      ? previous === null ? previous : null
      : previous?.identity === identity && previous.stream === stream ? previous : { identity, stream });
  }, []);
  const actions = useMemo(() => ({ select, load, read, activate }), [select, load, read, activate]);
  return { actions, attached };
}

export function storedPlayerAudio(storageKey: string): { volume: number; muted: boolean } {
  try {
    const stored = JSON.parse(localStorage.getItem(storageKey) || "{}") as { volume?: unknown; muted?: unknown };
    const storedVolume = Number(stored.volume);
    return {
      volume: Number.isFinite(storedVolume) ? Math.max(0, Math.min(1, storedVolume)) : 1,
      muted: stored.muted === true,
    };
  } catch {
    return { volume: 1, muted: false };
  }
}
