import { RotateCcw } from "lucide-react";
import { useT, type MessageKey } from "../../i18n";
import { UNAUTHORIZED_EVENT } from "../../lib/api";
import { formatPlaybackErrorMessage, playbackFailureActions, type PlaybackFailure, type PlaybackFailureAction } from "./playbackFailure";
import "./watchPlaybackError.css";

const labelKeys: Record<PlaybackFailureAction, MessageKey> = {
  "sign-in": "watch.playbackError.signIn",
  "wait-network": "watch.playbackError.waitNetwork",
  source: "watch.playbackError.source",
  compatibility: "watch.playbackError.compatibility",
  retry: "watch.playbackError.retry",
};

export function WatchPlaybackError({ error, online, guest, onSource, onRetry }: {
  error: PlaybackFailure;
  online: boolean;
  guest: boolean;
  onSource?: () => void;
  onRetry: (compatibility: boolean) => void;
}) {
  const t = useT();
  const actions = playbackFailureActions(error, online, Boolean(onSource));
  const message = formatPlaybackErrorMessage(error);
  return <div className="player-error" role="alert">
    <p>{message}</p>
    <div className="watch-playback-error-actions">{actions.map(action => {
      if (action === "wait-network") return <p key={action}>{t(labelKeys[action])}</p>;
      if (guest && action !== "sign-in") return null;
      const run = action === "sign-in" ? () => window.dispatchEvent(new Event(UNAUTHORIZED_EVENT))
        : action === "source" ? onSource : () => onRetry(action === "compatibility");
      return <button key={action} type="button" onClick={run}>
        {action === "retry" && <RotateCcw size={16} />}{t(labelKeys[action])}
      </button>;
    })}</div>
  </div>;
}
