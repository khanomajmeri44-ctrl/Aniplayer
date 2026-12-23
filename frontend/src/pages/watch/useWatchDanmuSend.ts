import { useLayoutEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, endpoints } from "../../lib/api";
import { currentSessionEpoch } from "../../lib/sessionEpoch";
import { tNow } from "../../i18n";

export type DanmuMode = 0 | 1 | 2;

type Draft = {
  identity: string;
  text: string;
  mode: DanmuMode;
  color: number;
  note: string;
  status: "idle" | "sending" | "ok" | "error";
};

type Options = {
  identity: string;
  account: string;
  allowed: boolean;
  media: Parameters<typeof endpoints.danmuPlayMatch>[0];
  position: () => number;
};

/** Keep one draft while controls move in and out of fullscreen. */
export function useWatchDanmuSend({ identity, account, allowed, media, position }: Options) {
  const [stored, setStored] = useState<Draft | null>(null);
  const pending = useRef(new Set<string>());
  const initial: Draft = { identity, text: "", mode: 0, color: 0xffffff, note: "", status: "idle" };
  const draft = stored?.identity === identity ? stored : initial;
  const change = (patch: Partial<Omit<Draft, "identity">>) => {
    setStored(previous => ({ ...(previous?.identity === identity ? previous : initial), ...patch }));
  };
  const queryClient = useQueryClient();
  const statusKey = ["danmu-play-status", account] as const;
  const { data, isPending: checkingLogin } = useQuery({
    queryKey: statusKey,
    queryFn: endpoints.danmuPlayStatus,
    staleTime: 60_000,
    enabled: allowed,
  });
  const loggedIn = data?.logged_in === true;
  // A delayed resolution must not send on behalf of a different viewer or
  // after a media change, even if the viewer switches away and back.
  const generation = useRef(0);
  useLayoutEffect(() => () => { generation.current++; }, [identity, account, allowed, loggedIn]);
  const updateAccount = async (token?: string) => {
    const status = token === undefined ? await endpoints.unbindDanmuPlayAccount() : await endpoints.bindDanmuPlayAccount(token);
    await queryClient.cancelQueries({ queryKey: statusKey });
    queryClient.setQueryData(statusKey, status);
  };
  const send = async () => {
    const text = draft.text.trim();
    if (!allowed || !loggedIn || !text || pending.current.has(identity)) return;
    const start = generation.current;
    const session = currentSessionEpoch();
    const current = () => start === generation.current && session === currentSessionEpoch();
    const seconds = Math.max(0, position());
    pending.current.add(identity);
    change({ status: "sending", note: "" });
    try {
      const match = await endpoints.danmuPlayMatch(media);
      if (!current()) return;
      const resolvedId = match.episodeId;
      if (!match.ok || !Number.isSafeInteger(resolvedId) || resolvedId <= 0) {
        throw new ApiError("Unresolved episode", 404);
      }
      const result = await endpoints.danmuPlaySend({ episode_id: resolvedId, text, mode: draft.mode, color: draft.color, position: seconds });
      if (!current()) return;
      if (!result.ok || !result.sent) throw new Error(tNow("watch.danmuSend.unconfirmed"));
      setStored(previous => previous?.identity === identity
        ? { ...previous, text: "", status: "ok", note: tNow("watch.danmuSend.sent", { seconds: Math.floor(seconds) }) }
        : previous);
    } catch (error) {
      if (!current()) return;
      if (error instanceof ApiError && error.status === 409) void queryClient.invalidateQueries({ queryKey: statusKey });
      const detail = error instanceof Error ? error.message : String(error);
      const note = error instanceof ApiError && error.status === 404
        ? tNow("watch.danmuSend.chooseTarget")
        : tNow("watch.danmuSend.sendFailed", { detail });
      setStored(previous => previous?.identity === identity
        ? { ...previous, status: "error", note }
        : previous);
    } finally {
      pending.current.delete(identity);
      if (!current()) {
        setStored(previous => previous?.identity === identity && previous.status === "sending"
          ? { ...previous, status: "idle", note: "" } : previous);
      }
    }
  };
  return { draft, loggedIn, checkingLogin, updateAccount, change, send };
}

export type DanmuComposer = ReturnType<typeof useWatchDanmuSend>;
