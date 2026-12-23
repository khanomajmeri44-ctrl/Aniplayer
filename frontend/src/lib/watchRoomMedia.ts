export interface RoomMediaTarget {
  bangumi_id: number;
  episode: number;
  file: number;
  episode_kind?: "tv" | "sp";
}

export interface WatchRoom extends RoomMediaTarget {
  id: string;
  name: string;
  title: string;
  host_username: string;
  members: number;
  host_connected: boolean;
  created_at: number;
  updated_at: number;
}

export interface WatchRoomState {
  type: "state";
  position: number;
  duration: number;
  playing: boolean;
  buffering: boolean;
  playback_rate: number;
  server_time: number;
}

/** Keep the three-field TV wire format for existing room clients. */
export type RoomSyncMedia = readonly [number, number, number] | readonly [number, number, number, "sp"];

export function roomMedia(id: number, episode: number, file: number, kind: "tv" | "sp"): RoomSyncMedia {
  return kind === "sp" ? [id, episode, file, kind] : [id, episode, file];
}

export function roomMatches(room: RoomMediaTarget, id: number, episode: number, file: number, kind: "tv" | "sp"): boolean {
  return room.bangumi_id === id && Number(room.episode) === episode && Number(room.file) === file
    && (room.episode_kind || "tv") === kind;
}

export function roomJoinHref(room: RoomMediaTarget & { id: string }): string {
  const kind = room.episode_kind === "sp" ? "&kind=sp" : "";
  return `/watch?bangumi_id=${room.bangumi_id}&episode=${room.episode}&file=${room.file}${kind}&room=${encodeURIComponent(room.id)}`;
}
