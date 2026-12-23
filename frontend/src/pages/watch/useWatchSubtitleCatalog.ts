import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../../lib/api';
import { normalizeSubtitleCandidates, preferredSubtitle, lateDefaultSubtitleWithMode, normalizeSubtitleRenderMode, type PlayerSubtitleRenderMode } from '../../lib/subtitleMode';
import { playerMetrics } from '../../lib/playerMetrics';
import type { SubtitleItem } from './subtitleTypes';

/** Owns both startup publication and user refresh. A refresh supersedes startup
 * publication; source replacement/unmount retires every pending writer. */
export function useWatchSubtitleCatalog(
  identity: string, bangumiId: number, episode: number, file: number, kind: "tv" | "sp" = "tv", sourceVersion?: string,
) {
  const [items, setItems] = useState<SubtitleItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const ownerRef = useRef({ identity, disposed: false, revision: 0, request: null as AbortController | null, items: [] as SubtitleItem[] });
  useEffect(() => {
    const owner = { identity, disposed: false, revision: 0, request: null as AbortController | null, items: [] as SubtitleItem[] };
    ownerRef.current = owner;
    return () => { owner.disposed = true; owner.revision++; owner.request?.abort(); };
  }, [identity]);

  const beginStartup = useCallback(() => {
    const owner = ownerRef.current;
    if (owner.identity !== identity || owner.disposed) throw new DOMException('Subtitle source retired', 'AbortError');
    owner.request?.abort();
    owner.request = null;
    const revision = ++owner.revision;
    owner.items = [];
    setItems([]); setLoading(true); setError('');
    const current = () => !owner.disposed && revision === owner.revision;
    const publish = (next: SubtitleItem[], message = '') => {
      if (!current()) return false;
      owner.items = next; setItems(next); setError(message);
      return true;
    };
    return {
      late(next: SubtitleItem[], userSelected: boolean) {
        return publish(next) ? lateDefaultSubtitleWithMode(next, userSelected) : null;
      },
      initial(next: SubtitleItem[], message: string, explicit: { id: string | null; renderMode: PlayerSubtitleRenderMode } | null) {
        publish(next, message);
        const selected = preferredSubtitle(owner.items);
        return explicit ?? { id: selected?.id ?? null, renderMode: normalizeSubtitleRenderMode(selected?.render_mode) };
      },
      finish() { if (current()) setLoading(false); },
    };
  }, [identity]);

  const refresh = useCallback(async (): Promise<SubtitleItem[]> => {
    const owner = ownerRef.current;
    if (owner.disposed || owner.identity !== identity) return [];
    owner.request?.abort();
    const request = new AbortController(), revision = ++owner.revision;
    owner.request = request;
    const current = () => !owner.disposed && !request.signal.aborted && revision === owner.revision;
    playerMetrics().record('subtitle_catalog_request', undefined, 'user-refresh');
    setLoading(true); setError('');
    try {
      const version = sourceVersion ? `&source_version=${encodeURIComponent(sourceVersion)}` : "";
      const payload = await api<{ subtitles?: SubtitleItem[] }>(`/api/subtitles?bangumi_id=${bangumiId}&episode=${episode}&file=${file}${kind === "sp" ? "&kind=sp" : ""}${version}`, { signal: request.signal });
      if (!current()) return [];
      const next = normalizeSubtitleCandidates(payload.subtitles || []);
      owner.items = next; setItems(next);
      return next;
    } catch (reason) {
      if (current()) setError(reason instanceof Error ? reason.message : String(reason));
      return [];
    } finally {
      if (current()) setLoading(false);
      if (owner.request === request) owner.request = null;
    }
  }, [identity, bangumiId, episode, file, kind, sourceVersion]);
  return { items, loading, error, beginStartup, refresh };
}
