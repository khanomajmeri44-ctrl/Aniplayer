export type PlaybackAudioTrack = {
  stream_index: number;
  codec: string;
  language: string;
  title: string;
  default: boolean;
};

export type VideoMeta = {
  title: string;
  raw_title?: string;
  group_name?: string;
  cover?: string;
  episode: number;
  duration?: number;
  file: {
    index: number;
    name?: string;
    size: number;
    height?: number;
    codec_name?: string;
    pix_fmt?: string;
    audio_codec?: string;
    audio_tracks?: PlaybackAudioTrack[];
    compatibility_required?: boolean;
    quality_options?: Array<{ height: number; label: string }>;
    source_id?: string;
    source_version?: string;
    source_label?: string;
    /** B2 目录码: source_label 为兜底「本地媒体」时按 catalog.localMedia 渲染。 */
    source_label_kind?: string | null;
    media_info?: Record<string, unknown>;
  };
  playback_profiles?: {
    ladder: Array<{ id: string; height: number; label: string; video_kbps: number; audio_kbps: number }>;
    encode_policy: string;
    multi_variant_available: boolean;
    measured_recipe?: unknown;
    source_height_adaptive?: number[];
  };
  files?: Array<{
    index: number;
    name?: string;
    size: number;
    source_id: string;
    source_version?: string;
    source_label: string;
    source_label_kind?: string | null;
    /** 同一作品的多副本片源: 副本条目标题(有几份副本就显示几个片源)。 */
    copy_label?: string;
    media_info?: {
      height?: number;
      width?: number;
      codec_name?: string;
      pix_fmt?: string;
      audio_codec?: string;
    };
  }>;
};

export type VideoSource = NonNullable<VideoMeta["files"]>[number];

export type TranscodeStatus = {
  ok: boolean;
  key: string;
  status: string;
  ready: boolean;
  playlist_url?: string;
  error?: string;
  /** Confirmed hardware decode failure only; authorizes one distinct CPU request. */
  hardware_recovery?: "software";
  duration?: number;
  transcoded_until?: number;
  source?: { start_time?: number; duration?: number; audio_stream?: number };
  quality?: { height?: unknown; measured?: unknown; profile?: { id?: unknown; height?: unknown };
    source_height?: unknown; multi_variant?: unknown; source_height_adaptive?: unknown };
};
