import { useCallback, useEffect, useRef } from "react";
import { preferredSubtitle, type PlayerSubtitleRenderMode, type SubtitleCandidate } from "../../lib/subtitleMode";
import { tNow } from "../../i18n";

/** 「没有可用字幕」终判文案：调用时取当前语言（不在模块顶层固化）。 */
const noTrackMessage = () => tNow("watch.subtitleFallback.noTrack");

type Options = {
  identity: string;
  selected: string | null;
  mode: PlayerSubtitleRenderMode;
  items: SubtitleCandidate[];
  catalogLoading?: boolean;
  setLoading: (value: boolean) => void;
  setError: (message: string) => void;
  setSelected: (id: string) => void;
  setMode: (mode: PlayerSubtitleRenderMode) => void;
};

/** Automatic recovery owns subtitle selection only. It has no media-source,
 * playback, quality or transcoder port: a failed optional track cannot pause
 * a healthy picture. Explicit manual high-fidelity selection stays separate. */
export function useSubtitleFallback({ identity, selected, mode, items, catalogLoading = false, setLoading, setError, setSelected, setMode }: Options) {
  const failed = useRef(new Set<string>());
  // 轨道失败时目录可能正在刷新（手动 refresh 会先清空 items）：此时不能立刻
  // 终判「没有可用字幕」，先挂起，等候选目录定案后由下方 effect 自动接续。
  const deferred = useRef(false);
  useEffect(() => { failed.current = new Set(); deferred.current = false; }, [identity]);
  const attach = useCallback((candidates: SubtitleCandidate[]) => {
    const fallback = preferredSubtitle(candidates);
    if (!fallback) {
      setLoading(false);
      setError(noTrackMessage());
      return;
    }
    setError("");
    setSelected(fallback.id);
    // Burn-capable text subtitles also have a server VTT representation.
    // Recovery uses it; only an explicit user selection may restart a burn.
    setMode("track");
  }, [setError, setLoading, setMode, setSelected]);
  useEffect(() => {
    if (!deferred.current || catalogLoading) return;
    deferred.current = false;
    if (!selected || mode !== "track") return;
    const candidates = items.filter(item => !item.image && !failed.current.has(item.id));
    if (!candidates.length) {
      setLoading(false);
      setError(noTrackMessage());
      return;
    }
    attach(candidates);
  }, [attach, catalogLoading, items, mode, selected, setError, setLoading, setMode, setSelected]);
  return useCallback(() => {
    if (!selected || mode !== "track") return;
    failed.current.add(selected);
    // Image subtitles (PGS/VobSub) cannot be served as WebVTT tracks; skip them
    // during automatic track-mode recovery so they are never requested via VTT.
    const candidates = items.filter(item => !item.image && !failed.current.has(item.id));
    if (!candidates.length) {
      if (catalogLoading) {
        deferred.current = true;
        return;
      }
      setLoading(false);
      setError(noTrackMessage());
      return;
    }
    attach(candidates);
  }, [attach, catalogLoading, items, mode, selected, setError, setLoading]);
}
