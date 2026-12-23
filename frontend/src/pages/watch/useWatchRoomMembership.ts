import { useEffect, useRef, useState, type RefObject } from "react";
import { useNavigate } from "react-router-dom";
import { tNow } from "../../i18n";
import { endpoints } from "../../lib/api";
import { episodeDisplayLabel } from "../../lib/episodeNumber";
import { playerMetrics } from "../../lib/playerMetrics";
import { watchPlaybackHref } from "../../lib/watchPlaybackHref";
import { roomJoinHref, roomMatches, type WatchRoom, type WatchRoomState } from "../../lib/watchRoomMedia";
import type { WatchRoomSync } from "../../lib/watchRoomSync";
import type { EpisodeMedia } from "../../types";
import { useWatchRoomConnection } from "./useWatchRoomConnection";

type Role = "guest" | "host" | null;
type SwitchTarget = { bangumiId: number; episode: number; file: number; kind: "tv" | "sp"; title: string };
interface Membership {
  roomId: string;
  roomRole: Role;
  roomRoleRef: RefObject<Role>;
  roomCoordinator: WatchRoomSync;
  bangumiId: number;
  episode: number;
  file: number;
  episodeKind: "tv" | "sp";
  currentEpisode?: EpisodeMedia;
  title?: string;
  startupIdentity: string;
  setRoomId(id: string): void;
  setRoomRole(role: Role): void;
  setRoomWaiting: (notice: string) => void;
  setCoordinatedMedia(identity: string): void;
  resetPlayback(): void;
  onGuest(): void;
  hostState: () => Omit<WatchRoomState, "type" | "server_time"> | null;
  followState: (state: WatchRoomState, force?: boolean) => void;
}

const explain = (error: unknown) => error instanceof Error ? error.message : String(error);

/** A response belongs only to the route that initiated it. The room socket
 * remains authoritative when it delivers a move before the HTTP response. */
export function useWatchRoomMembership(ports: Membership) {
  const { roomId, roomRole, bangumiId, episode, file, episodeKind, title, currentEpisode, startupIdentity } = ports;
  const navigate = useNavigate();
  const roomSocketRef = useRef<WebSocket | null>(null);
  const [roomInfo, setRoomInfo] = useState<WatchRoom | null>(null);
  const [roomMembers, setRoomMembers] = useState(0);
  const [roomDialog, setRoomDialog] = useState(false);
  const [roomName, setRoomName] = useState("");
  const [roomError, setRoomError] = useState("");
  const action = useRef<AbortController | null>(null);
  const [busyFor, setBusyFor] = useState<string | null>(null);
  const identity = JSON.stringify([roomId, startupIdentity]);
  const label = episodeDisplayLabel(episodeKind, currentEpisode, episode);
  const media = { bangumi_id: bangumiId, episode, file, episode_kind: episodeKind };
  const roomBusy = busyFor === identity;

  useEffect(() => () => {
    if (action.current) {
      action.current.abort();
      action.current = null;
      setBusyFor(null);
    }
  }, [identity]);

  function updateRoomQuery(nextRoomId: string) {
    const url = new URL(window.location.href);
    if (nextRoomId) url.searchParams.set("room", nextRoomId);
    else url.searchParams.delete("room");
    window.history.replaceState(window.history.state, "", url.pathname + url.search + url.hash);
    ports.setRoomId(nextRoomId);
  }

  function resetRoomState() {
    action.current?.abort();
    action.current = null;
    setBusyFor(null);
    ports.resetPlayback();
    roomSocketRef.current?.close();
    roomSocketRef.current = null;
    ports.setRoomRole(null);
    setRoomInfo(null);
    setRoomMembers(0);
    ports.setRoomWaiting("");
    updateRoomQuery("");
  }

  useWatchRoomConnection(roomId, bangumiId, episode, file, roomSocketRef, ports.roomCoordinator, {
    role: () => ports.roomRoleRef.current,
    hostState: ports.hostState,
    joined: (room, role) => {
      if (role === "guest") ports.onGuest();
      ports.setRoomRole(role);
      setRoomInfo(room);
      setRoomMembers(Number(room.members || 0));
      ports.setRoomWaiting(role === "guest" ? tNow("watch.room.syncingHost") : "");
    },
    moveHost: room => endpoints.moveWatchRoom(room.id, { ...media, title: title ? title + " · " + label : undefined }),
    followMedia: room => {
      action.current?.abort();
      const href = ports.roomRoleRef.current === "host"
        ? watchPlaybackHref(room.bangumi_id, room.episode, room.file, room.episode_kind, room.id)
        : roomJoinHref(room);
      navigate(href, { replace: true });
    },
    followState: ports.followState,
    members: setRoomMembers, status: ports.setRoomWaiting,
    supported: value => ports.setCoordinatedMedia(value ? startupIdentity : ""),
    failed: setRoomError,
    closed: reason => { setRoomError(reason); setRoomDialog(true); resetRoomState(); },
    record: (event, role) => playerMetrics().record(event, undefined, role),
  }, episodeKind);

  useEffect(() => {
    if (roomRole !== "host" || !roomId || !title || !roomInfo || roomInfo.id !== roomId || roomBusy) return;
    if (!roomMatches(roomInfo, bangumiId, episode, file, episodeKind)) return;
    const expectedTitle = title + " · " + label;
    if (roomInfo.title === expectedTitle) return;
    const request = new AbortController();
    void endpoints.moveWatchRoom(roomId, {
      bangumi_id: bangumiId, episode, file, episode_kind: episodeKind, title: expectedTitle,
    }, request.signal).then(() => {
      if (!request.signal.aborted) setRoomInfo(prev => prev === roomInfo ? { ...prev, title: expectedTitle } : prev);
    }).catch(() => undefined);
    return () => request.abort();
  }, [bangumiId, label, episode, episodeKind, file, title, roomId, roomInfo, roomRole, roomBusy]);

  async function run(task: (signal: AbortSignal) => Promise<void>, forward = false) {
    if (action.current) return;
    const controller = new AbortController();
    action.current = controller;
    setBusyFor(identity);
    setRoomError("");
    try {
      await task(controller.signal);
    } catch (reason) {
      if (controller.signal.aborted) return;
      if (forward) throw reason;
      setRoomError(explain(reason));
    } finally {
      if (action.current === controller) {
        action.current = null;
        setBusyFor(null);
      }
    }
  }

  const createRoom = async () => {
    const name = roomName.trim();
    if (!name || roomId) return;
    await run(async signal => {
      const payload = await endpoints.createWatchRoom({
        ...media, name, title: (title || tNow("watch.common.watchTogether")) + " · " + label,
      }, signal);
      if (signal.aborted) return;
      setRoomInfo(payload.room);
      setRoomMembers(payload.room.members);
      updateRoomQuery(payload.room.id);
    });
  };

  const leaveRoom = () => run(async signal => {
    if (ports.roomRoleRef.current === "host" && roomId) await endpoints.closeWatchRoom(roomId, signal);
    if (signal.aborted) return;
    resetRoomState();
    setRoomDialog(false);
  });

  const switchRoomMedia = (target: SwitchTarget) => run(async signal => {
    if (roomId && ports.roomRoleRef.current === "host") {
      await endpoints.moveWatchRoom(roomId, {
        bangumi_id: target.bangumiId, episode: target.episode, file: target.file, episode_kind: target.kind, title: target.title,
      }, signal);
    }
    if (!signal.aborted) navigate(watchPlaybackHref(target.bangumiId, target.episode, target.file, target.kind, roomId));
  }, true);

  return {
    roomDialog, setRoomDialog, roomInfo, roomMembers, roomName, setRoomName, roomError,
    setRoomError, roomBusy, createRoom, leaveRoom, switchRoomMedia,
  };
}
