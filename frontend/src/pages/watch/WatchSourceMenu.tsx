import { Check, Layers3 } from "lucide-react";
import { sourceLabel } from "../../lib/catalogText";
import { tNow, useT } from "../../i18n";
import { WatchControlMenu } from "./WatchControlMenu";
import type { MenuName } from "./useWatchPlayerInteractions";
import type { PlaybackAudioTrack, VideoMeta, VideoSource } from "./videoTypes";
import "./watchSourceMenu.css";

function mediaSize(value: number): string {
  if (!Number.isFinite(value) || value <= 0) return tNow("watch.srcmenu.sizeUnknown");
  const units = ["B", "KB", "MB", "GB", "TB"];
  let number = value;
  let index = 0;
  while (number >= 1024 && index < units.length - 1) {
    number /= 1024;
    index += 1;
  }
  return `${number >= 100 || index === 0 ? number.toFixed(0) : number.toFixed(1)} ${units[index]}`;
}

type Props = {
  meta: VideoMeta | null;
  file: number;
  stream: number | null;
  guest: boolean;
  loading: boolean;
  open: boolean;
  onOpen: (name: MenuName | null) => void;
  onSource: (source: VideoSource) => void;
  onAudio: (track: PlaybackAudioTrack | null) => void;
};

export function WatchSourceMenu({ meta, file, stream, guest, loading, open, onOpen, onSource, onAudio }: Props) {
  const t = useT();
  const sources = meta?.files ?? [];
  const tracks = meta?.file.audio_tracks ?? [];
  const showSources = sources.length > 1;
  const showTracks = !guest && tracks.length > 1;
  if (!showSources && !showTracks) return null;
  return <WatchControlMenu name="sources" label={showSources ? t("watch.srcmenu.sources") : t("watch.srcmenu.tracks")} icon={<Layers3 />}
    open={open} onOpen={onOpen} onClose={() => onOpen(null)} wide>
    {showSources && <>
      <div className="menu-title">{t("watch.srcmenu.sources")}</div>
      <div className="video-source-list playback-source-files">
        {sources.map(source => {
          const info = source.media_info || {};
          const height = Number(info.height || 0);
          const codec = String(info.codec_name || "").toUpperCase();
          const audio = String(info.audio_codec || "").toUpperCase();
          const label = sourceLabel(source.source_label, source.source_label_kind, t);
          const filename = source.name?.trim() ? source.name : undefined;
          const copy = source.copy_label?.trim();
          const detail = [copy ? t("watch.srcmenu.copyLabel", { name: copy }) : filename && filename !== label ? label : "",
            height ? `${height}P` : "", codec, audio, mediaSize(source.size)].filter(Boolean).join(" · ");
          return <button key={source.source_id} type="button" className={source.index === file ? "selected" : ""} disabled={guest}
            onClick={() => onSource(source)}>
            <span><b>{filename ?? label}</b><small>{detail}</small></span>
            {source.index === file && <Check size={16} />}
          </button>;
        })}
      </div>
    </>}
    {showTracks && <>
      <div className="menu-title">{t("watch.srcmenu.tracks")}</div>
      <div className="video-source-list">
        <button type="button" role="menuitemradio" aria-checked={stream === null} className={stream === null ? "selected" : ""}
          disabled={loading} onClick={() => onAudio(null)}><span>{t("watch.srcmenu.defaultTrack")}</span>{stream === null && <Check size={16} />}</button>
        {tracks.map((track, index) => {
          const selected = track.stream_index === stream;
          const detail = [track.language !== "und" ? track.language : "", track.codec.toUpperCase(), track.default ? t("watch.srcmenu.sourceDefault") : ""]
            .filter(Boolean).join(" · ");
          return <button key={track.stream_index} type="button" role="menuitemradio" aria-checked={selected} disabled={loading}
            className={selected ? "selected" : ""} onClick={() => onAudio(track)}>
            <span><b>{track.title || t("watch.srcmenu.trackNumber", { n: index + 1 })}</b>{detail && <small>{detail}</small>}</span>
            {selected && <Check size={16} />}
          </button>;
        })}
      </div>
    </>}
  </WatchControlMenu>;
}
