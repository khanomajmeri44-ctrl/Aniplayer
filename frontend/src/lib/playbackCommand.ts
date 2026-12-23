import { toggledPlaybackIntent } from './playerLayout';
import { tNow } from '../i18n';
export type PlaybackCommand = 'play' | 'pause' | 'toggle';
export type PlaybackCommandPorts = {
  guest: () => boolean; video: () => HTMLVideoElement | null; terminal: () => boolean; blocked: () => boolean;
  intent: () => boolean; loading: () => boolean; setIntent: (value: boolean) => void;
  retry: () => Promise<void>; buffered: () => void; fallback: () => Promise<void>;
  unlockGuest?: () => boolean;
  coordinate?: (requested: boolean) => boolean;
  paused: () => void; hint: (message: string) => void; failed: (reason: unknown) => void;
};
/** Explicit buttons and intent toggles use the same owner; browser denial is retryable. */
export async function runPlaybackCommand(command: PlaybackCommand, p: PlaybackCommandPorts): Promise<void> {
  if (p.guest()) {
    if (command !== 'pause' && p.unlockGuest?.()) return;
    p.hint(tNow('watch.playbackCommand.guestControlled'));
    return;
  }
  const video = p.video(); if (!video) return;
  const requested = command === 'play' || (command === 'toggle' && (p.blocked() || toggledPlaybackIntent(p.intent(), p.loading(), video.paused)));
  if (p.coordinate?.(requested)) { p.setIntent(requested); return; }
  if (!requested) { p.setIntent(false); video.pause(); p.paused(); return; }
  p.setIntent(true);
  if (p.terminal()) { try { await p.retry(); } catch (reason) { p.failed(reason); } return; }
  if (p.loading()) { p.hint(tNow('watch.playbackCommand.resumeWhenReady')); return; }
  try { p.buffered(); } catch { try { await p.fallback(); } catch (reason) { p.failed(reason); } }
}
export function playbackControlPauses(intent: boolean, playing: boolean, blocked: boolean): boolean { return playing || (intent && !blocked); }
export function playbackConnectionNotice(connection: 'online' | 'offline' | 'recovering', intent: boolean): string | null {
  if (connection === 'online') return null;
  if (!intent) return connection === 'offline' ? tNow('watch.playbackCommand.offline') : tNow('watch.playbackCommand.online');
  return connection === 'offline' ? tNow('watch.playbackCommand.offlineResume') : tNow('watch.playbackCommand.networkResuming');
}
