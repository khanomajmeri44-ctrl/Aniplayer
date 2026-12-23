import { useCallback, useEffect, useRef, useState } from "react";
import { profileById } from "../../lib/playbackPolicy";
import { tNow } from "../../i18n";

type Ports = {
  read: () => { activeProfileId: string | null; position: number; intent: boolean };
  select: (id: string) => void; coolUntil: (at: number) => void; clearStalls: () => void;
  record: (id: string, reason?: string) => void; intent: (value: boolean) => void;
  prepare: (position: number, profile: string) => Promise<boolean>; fail: (message: string) => void;
};

/** Owns profile-change feedback and its lifecycle. Preparation settling only
 * clears the pending message; the media presentation owner reports output. */
export function useWatchProfileChange(ports: Ports) {
  const live = useRef(ports), lifecycle = useRef({ mounted: true, generation: 0 });
  const [notice, setNotice] = useState("");
  useEffect(() => { live.current = ports; }, [ports]);
  useEffect(() => {
    const state = lifecycle.current;
    state.mounted = true;
    return () => { state.mounted = false; state.generation++; };
  }, []);
  const change = useCallback(async (id: string, reason?: string) => {
    const owner = live.current, state = owner.read();
    if (state.activeProfileId === id) return;
    const token = ++lifecycle.current.generation;
    owner.select(id); owner.coolUntil(Date.now() + 30_000); owner.clearStalls(); owner.record(id, reason);
    setNotice(tNow("watch.profileChange.adjusting", { target: profileById(id)?.label || id }));
    owner.intent(state.intent);
    try {
      await owner.prepare(state.position, id);
    } catch (error) {
      if (lifecycle.current.mounted && token === lifecycle.current.generation) owner.fail(error instanceof Error ? error.message : String(error));
    } finally {
      if (lifecycle.current.mounted && token === lifecycle.current.generation) setNotice("");
    }
  }, []);
  return { change, notice };
}
