"""Audio stream metadata and validated stream selection for playback."""

from typing import Any, TypedDict


class PlaybackAudioTrack(TypedDict):
    stream_index: int
    codec: str
    language: str
    title: str
    default: bool


def inspect_audio_tracks(streams: list[dict[str, Any]]) -> list[PlaybackAudioTrack]:
    tracks: list[PlaybackAudioTrack] = []
    for stream in streams:
        index = stream.get("index")
        if stream.get("codec_type") != "audio" or type(index) is not int or index < 0:
            continue
        tags = stream.get("tags") or {}
        tracks.append({
            "stream_index": index,
            "codec": str(stream.get("codec_name") or "").strip().lower(),
            "language": str(tags.get("language") or "").strip().lower(),
            "title": str(tags.get("title") or "").strip(),
            "default": (stream.get("disposition") or {}).get("default") == 1,
        })
    return sorted(tracks, key=lambda track: track["stream_index"])


def requested_audio_track(value: Any, metadata: dict[str, Any]) -> PlaybackAudioTrack | None:
    if value is None:
        return None
    if type(value) is not int or value < 0:
        raise ValueError("无效的音轨编号")
    tracks: list[PlaybackAudioTrack] = metadata.get("audio_tracks") or []
    for track in tracks:
        if track["stream_index"] == value:
            return track
    raise ValueError("该片源中找不到所选音轨")
