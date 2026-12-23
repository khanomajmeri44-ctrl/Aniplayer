import { useLayoutEffect, useRef, useState } from 'react';
import { Play } from 'lucide-react';
import { useT } from "../i18n";

type Placement = { top: number; size: number };

/** Owns only the center target's available layout space. Playback/room
 * authority and media lifetimes stay with the supplied command and caller. */
export default function PlayerCenterPlay({ disabled, onPlay }: { disabled: boolean; onPlay: () => void }) {
  const t = useT();
  const button = useRef<HTMLButtonElement>(null);
  const [placement, setPlacement] = useState<Placement | null>(null);
  useLayoutEffect(() => {
    const parent = button.current?.parentElement;
    if (!parent) return;
    const controls = parent.querySelector<HTMLElement>(':scope > .modern-controls');
    let active = true;
    const measure = () => {
      if (!active) return;
      // Layout dimensions also work in rotated soft-landscape fullscreen.
      // Reserve the toolbar even while faded out, so hover cannot move the
      // target under the pointer. Its wrap/font/viewport changes are observed.
      const available = Math.max(0, parent.clientHeight - (controls?.offsetHeight ?? 0));
      // Existing hover grows the circle1.06x; retain a small clear border and
      // the44px touch minimum. In shorter space use the existing toolbar Play.
      const size = Math.min(74, (available - 2) / 1.06);
      const next = size >= 44 ? { top: available / 2, size } : null;
      setPlacement(previous => previous?.top === next?.top && previous?.size === next?.size ? previous : next);
    };
    measure();
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure);
    observer?.observe(parent);
    if (controls) observer?.observe(controls);
    if (!observer) window.addEventListener('resize', measure);
    return () => {
      active = false;
      observer?.disconnect();
      if (!observer) window.removeEventListener('resize', measure);
    };
  }, []);
  return <button ref={button} className="center-play" aria-label={t("watch.centerplay.play")} disabled={disabled} onClick={onPlay}
    style={placement ? { top: placement.top, width: placement.size, height: placement.size } : { display: 'none' }}>
    <Play />
  </button>;
}
