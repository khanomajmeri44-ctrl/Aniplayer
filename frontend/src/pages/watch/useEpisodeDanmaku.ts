import { useCallback, useEffect, useRef, useState } from "react";

import { endpoints } from "../../lib/api";
import { loadDanmakuRuntime } from "../../lib/danmakuRuntime";
import { playerMetrics } from "../../lib/playerMetrics";
import type { DanmakuPayload } from "../../types";
import type { ApiTimingObserver } from "../../lib/apiTiming";
import { tNow } from "../../i18n";

const MATCH_POLL_LIMIT = 30;
const MATCH_POLL_DELAY_MS = 5000;

type Scope = { identity: string; controller: AbortController };

/** This media generation owns initial reads, refresh, matching and cleanup.
 * Preferences/appearance remain separate and never wait for video metadata. */
export function useEpisodeDanmaku(userId: string, bangumiId: number, episode: number, file: number, enabledPreference?: boolean,
                                  episodeKind: "tv" | "sp" = "tv") {
  const identity = `${userId}:${bangumiId}:${episodeKind}:${episode}:${file}`;
  const scopeRef = useRef<Scope | null>(null);
  const sequenceRef = useRef(0);
  const [danmakuPayload, setPayload] = useState<DanmakuPayload | null>(null);
  const [danmakuLoading, setLoading] = useState(false);
  const [danmakuError, setDanmakuError] = useState("");
  const [danmakuMatchOpen, setDanmakuMatchOpen] = useState(false);
  const [danmakuEnabled, setDanmakuEnabled] = useState(enabledPreference !== false);
  const pollTimerRef = useRef<number | null>(null);
  useEffect(() => { setDanmakuEnabled(enabledPreference !== false); }, [enabledPreference]);

  const read = useCallback((signal: AbortSignal, onTiming: ApiTimingObserver) =>
    endpoints.danmaku(bangumiId, episode, file, signal, onTiming, episodeKind), [bangumiId, episode, file, episodeKind]);

  const run = useCallback(async function request(
    owner: string, load: (signal: AbortSignal, onTiming: ApiTimingObserver) => Promise<DanmakuPayload>, refresh = false,
    attempt = 0,
  ): Promise<void> {
    const scope = scopeRef.current;
    if (!scope || scope.identity !== owner || scope.controller.signal.aborted) return;
    if (pollTimerRef.current !== null) {
      window.clearTimeout(pollTimerRef.current);
      pollTimerRef.current = null;
    }
    const sequence = ++sequenceRef.current;
    const current = () => scopeRef.current === scope && !scope.controller.signal.aborted && sequence === sequenceRef.current;
    setLoading(true);
    setDanmakuError("");
    try {
      // WatchPage registers this hook before its playback-session effect.
      // Bind after that synchronous effect batch, without waiting for media,
      // preferences or any other request. Also fence departure in this gap.
      await Promise.resolve();
      if (!current()) return;
      const generation = playerMetrics().sessionGeneration;
      const payload = await load(scope.controller.signal, timing => {
        if (current() && generation === playerMetrics().sessionGeneration) playerMetrics().recordRequestTimings("danmaku", [timing]);
      });
      if (!current()) return;
      setPayload(payload);
      setDanmakuMatchOpen(payload.state === "needs_selection" && Boolean(payload.candidates?.length));
      if (payload.state === "ready" && payload.count > 0) playerMetrics().record("danmaku_ready", payload.count);
      if (payload.state === "disabled") setDanmakuError(payload.message || tNow("watch.episodeDanmaku.serviceUnconfigured"));
      if (payload.state === "unmatched") setDanmakuError(refresh ? tNow("watch.episodeDanmaku.refreshNoMatch") : tNow("watch.episodeDanmaku.noMatch"));
      // 后台匹配未出结果: 延时轮询取状态(结果落缓存后为快读), 上限防无限。
      if (payload.state === "matching" && current()) {
        if (attempt < MATCH_POLL_LIMIT) {
          const timer = window.setTimeout(() => {
            if (current() && scopeRef.current?.identity === owner) {
              // A poll is always a read. Never replay a manual POST.
              void request(owner, read, refresh, attempt + 1);
            }
          }, MATCH_POLL_DELAY_MS);
          pollTimerRef.current = timer;
          return;
        }
        setDanmakuError(tNow("watch.episodeDanmaku.matchingInBackground"));
      }
    } catch (reason) {
      if (current()) setDanmakuError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      if (current()) setLoading(false);
    }
  }, [read]);

  useEffect(() => {
    const scope = { identity, controller: new AbortController() };
    scopeRef.current = scope;
    if (pollTimerRef.current !== null) {
      window.clearTimeout(pollTimerRef.current);
      pollTimerRef.current = null;
    }
    setPayload(null);
    setDanmakuError("");
    setDanmakuMatchOpen(false);
    setLoading(false);
    if (danmakuEnabled && bangumiId > 0) {
      void loadDanmakuRuntime().catch(() => undefined);
      void run(identity, read);
    }
    return () => {
      scope.controller.abort();
      if (pollTimerRef.current !== null) window.clearTimeout(pollTimerRef.current);
      if (scopeRef.current === scope) scopeRef.current = null;
    };
  }, [bangumiId, danmakuEnabled, identity, read, run]);

  const chooseDanmaku = useCallback((episodeId: number) => run(identity,
    (signal) => endpoints.chooseDanmaku({ bangumi_id: bangumiId, episode, episode_kind: episodeKind, file, episode_id: episodeId }, signal)),
  [bangumiId, episode, episodeKind, file, identity, run]);
  const refreshDanmaku = useCallback(() => run(identity,
    (signal) => endpoints.refreshDanmaku({ bangumi_id: bangumiId, episode, episode_kind: episodeKind, file }, signal), true),
  [bangumiId, episode, episodeKind, file, identity, run]);
  return { danmakuEnabled, setDanmakuEnabled, danmakuPayload, danmakuLoading, danmakuError, setDanmakuError, danmakuMatchOpen, setDanmakuMatchOpen, chooseDanmaku, refreshDanmaku };
}
