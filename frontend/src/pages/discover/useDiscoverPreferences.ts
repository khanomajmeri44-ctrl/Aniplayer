import { useCallback, useEffect, useRef, useState } from "react";
import type { Preferences } from "../../types";

/** Discover keeps local tab state for instant feedback while preferences are
 * still loading. Adopt the persisted values once, but never overwrite a choice
 * the user already made during that loading window. */
export function useDiscoverPreferences(preferences: Preferences, ready: boolean) {
  const [day, setDay] = useState(preferences.last_discover_day || "Sun");
  const [quick, setQuick] = useState(preferences.follow_quick_auto !== false);
  const chosenDay = useRef(false);
  const chosenQuick = useRef(false);
  const hydrated = useRef(false);
  useEffect(() => {
    if (!ready || hydrated.current) return;
    hydrated.current = true;
    if (!chosenDay.current) setDay(preferences.last_discover_day || "Sun");
    if (!chosenQuick.current) setQuick(preferences.follow_quick_auto !== false);
  }, [preferences, ready]);
  const chooseDay = useCallback((value: string) => {
    chosenDay.current = true;
    setDay(value);
  }, []);
  const chooseQuick = useCallback((value: boolean) => {
    chosenQuick.current = true;
    setQuick(value);
  }, []);
  return { day, quick, chooseDay, chooseQuick };
}
