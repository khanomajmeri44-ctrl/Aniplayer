// A long-lived tab can refer to a module retired by a later deployment.
// Reload at most once per minute, and only if the guard survives navigation.
// Otherwise let the import reject so its caller can offer manual recovery.
const KEY = "ab-chunk-reload-at";
const WINDOW_MS = 60_000;

export function recoverChunk(event: Event): void {
  // A background module failure must never tear down an active media session.
  if (window.document?.querySelector("video, audio")) return;
  const now = Date.now();
  try {
    const storage = window.sessionStorage;
    const last = Number(storage.getItem(KEY));
    if (last > 0 && last <= now && now - last <= WINDOW_MS) return;
    storage.setItem(KEY, String(now));
    if (storage.getItem(KEY) !== String(now)) return;
    window.location.reload();
    event.preventDefault();
  } catch {
    // Private browsing, storage quotas or a sandbox can block this path.
  }
}
