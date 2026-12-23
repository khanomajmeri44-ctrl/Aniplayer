import { useCallback, useState, useSyncExternalStore, type InputHTMLAttributes, type PointerEvent } from "react";
import { playbackTimeLabel, timelineTimeFromClientX, type PlayerTimeline } from "../lib/playerTimeline";
import { useT } from "../i18n";
import type { AcousticTimelineSegment } from "../types";
import TimelineSongMarkers from "./TimelineSongMarkers";

export default function PlayerTimelineControl({ timeline, active, inputProps, segments = [] }: {
  timeline: PlayerTimeline;
  active: boolean;
  inputProps?: Omit<InputHTMLAttributes<HTMLInputElement>, "value" | "max" | "min" | "type" | "step">;
  segments?: readonly AcousticTimelineSegment[];
}) {
  const t = useT();
  const subscribe = useCallback((listener: () => void) => active ? timeline.subscribe(listener) : () => undefined, [active, timeline]);
  const { position, duration } = useSyncExternalStore(subscribe, timeline.getSnapshot, timeline.getSnapshot);
  const [hoverTime, setHoverTime] = useState<number | null>(null);

  const handlePointerMove = useCallback((event: PointerEvent<HTMLDivElement>) => {
    if (event.pointerType === "touch" || !Number.isFinite(duration) || duration <= 0) return;
    const rect = event.currentTarget.getBoundingClientRect();
    const time = timelineTimeFromClientX(event.clientX, rect, duration);
    if (time !== null) setHoverTime(time);
  }, [duration]);

  const handlePointerLeave = useCallback(() => {
    setHoverTime(null);
  }, []);

  const canPreview = duration > 0;
  const showOverlay = canPreview && (segments.length > 0 || hoverTime !== null);

  return <div className="seek-control">
    <div
      className="seek-track-wrap"
      onPointerMove={canPreview ? handlePointerMove : undefined}
      onPointerLeave={canPreview ? handlePointerLeave : undefined}
    >
      <input {...inputProps} aria-label={t("watch.timeline.aria")} type="range" min={0} max={duration || 1} step={0.1} value={Math.min(position, duration || position)} />
      {showOverlay && (
        <TimelineSongMarkers
          segments={segments}
          duration={duration}
          position={position}
          hoverTime={hoverTime}
        />
      )}
    </div>
    <span>{playbackTimeLabel(position)} / {playbackTimeLabel(duration)}</span>
  </div>;
}
