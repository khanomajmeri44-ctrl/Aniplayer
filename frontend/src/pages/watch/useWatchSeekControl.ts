import { useEffect, useRef, type InputHTMLAttributes, type PointerEvent, type RefObject } from "react";
import { timelineTimeFromClientX } from "../../lib/playerTimeline";
import { SeekPreview } from "../../lib/seekPreview";

type SeekDependencies = {
  identity: string;
  seeking: RefObject<boolean>;
  resume: RefObject<boolean>;
  video: RefObject<HTMLVideoElement | null>;
  intent: RefObject<boolean>;
  guest: RefObject<"host" | "guest" | null>;
  position: (value: number) => void;
  seek: (value: number, resume: boolean) => Promise<void>;
  requestIntent: (value: boolean) => void;
  clearKeyboard: () => void;
  failed: (error: unknown) => void;
  recover: () => void;
  denied: () => void;
};

function pointerTimeForInput(event: PointerEvent<HTMLInputElement>): number | null {
  const input = event.currentTarget;
  const max = Number(input.max);
  const step = Number(input.step);
  const rect = input.getBoundingClientRect();
  return timelineTimeFromClientX(event.clientX, rect, max, Number.isFinite(step) && step > 0 ? step : 0.1);
}

/** Owns the progress-input preview/commit lifecycle. Media source switching,
 * buffer gates and watch-room authority stay behind the supplied ports. */
export function useWatchSeekControl(dependencies: SeekDependencies) {
  const latestRef = useRef(dependencies);
  useEffect(() => { latestRef.current = dependencies; });
  const controlRef = useRef<SeekPreview | null>(null);
  const pointerDraggingRef = useRef(false);
  useEffect(() => {
    const control = new SeekPreview({
      preview: value => {
        const ports = latestRef.current;
        if (!ports.seeking.current) ports.resume.current = ports.intent.current || Boolean(ports.video.current && !ports.video.current.paused);
        ports.seeking.current = true;
        ports.position(value);
      },
      apply: async value => {
        const ports = latestRef.current;
        if (ports.guest.current !== "guest") await ports.seek(value, ports.resume.current);
      },
      settled: keyboard => {
        latestRef.current.seeking.current = false;
        if (keyboard) latestRef.current.clearKeyboard();
      },
      failed: error => latestRef.current.failed(error),
    });
    controlRef.current = control;
    return () => { control.cancel(); controlRef.current = null; };
  }, []);
  useEffect(() => {
    pointerDraggingRef.current = false;
    controlRef.current?.cancel();
    return () => controlRef.current?.cancel();
  }, [dependencies.identity]);
  const allowed = () => {
    if (latestRef.current.guest.current !== "guest") return true;
    latestRef.current.denied();
    return false;
  };
  const inputProps: InputHTMLAttributes<HTMLInputElement> = {
    onPointerDown: event => {
      event.stopPropagation();
      if (event.currentTarget.disabled) return;
      if (event.pointerType === "mouse" && event.button !== 0) return;
      if (!allowed()) return;
      controlRef.current?.cancel();
      latestRef.current.clearKeyboard();
      const pointerTarget = pointerTimeForInput(event);
      if (pointerTarget !== null) {
        // Compute seek time with the exact same track geometry used by the hover
        // preview tooltip, avoiding native <input type="range"> thumb-inset drift.
        event.preventDefault();
        pointerDraggingRef.current = true;
        event.currentTarget.value = String(pointerTarget);
        controlRef.current?.preview(pointerTarget);
      } else {
        pointerDraggingRef.current = false;
        controlRef.current?.preview(Number(event.currentTarget.value));
      }
      latestRef.current.requestIntent(latestRef.current.resume.current);
      latestRef.current.video.current?.pause();
      event.currentTarget.setPointerCapture?.(event.pointerId);
    },
    onPointerMove: event => {
      if (!pointerDraggingRef.current || !allowed()) return;
      const pointerTarget = pointerTimeForInput(event);
      if (pointerTarget === null) return;
      event.currentTarget.value = String(pointerTarget);
      controlRef.current?.preview(pointerTarget);
    },
    onInput: event => { if (allowed()) controlRef.current?.preview(Number(event.currentTarget.value)); },
    onChange: event => { if (allowed()) controlRef.current?.preview(Number(event.currentTarget.value)); },
    onPointerUp: event => {
      event.stopPropagation();
      const wasDragging = pointerDraggingRef.current;
      pointerDraggingRef.current = false;
      if (allowed()) {
        const pointerTarget = wasDragging ? pointerTimeForInput(event) : null;
        const target = pointerTarget ?? Number(event.currentTarget.value);
        event.currentTarget.value = String(target);
        controlRef.current?.commit(target, 0);
      }
      const input = event.currentTarget;
      window.requestAnimationFrame(() => input.blur());
    },
    onBlur: () => {
      pointerDraggingRef.current = false;
      controlRef.current?.flush();
    },
    onLostPointerCapture: () => {
      pointerDraggingRef.current = false;
      controlRef.current?.flush();
    },
    onPointerCancel: () => {
      pointerDraggingRef.current = false;
      controlRef.current?.cancel();
      if (latestRef.current.intent.current) latestRef.current.recover();
    },
    onKeyUp: event => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End", "PageUp", "PageDown"].includes(event.key)) return;
      if (allowed()) controlRef.current?.commit(Number(event.currentTarget.value), 0);
      event.currentTarget.blur();
    },
  };
  return { inputProps, preview: (value: number) => { if (allowed()) controlRef.current?.preview(value); },
    commit: (value: number, delay = 220, keyboard = false) => { if (allowed()) controlRef.current?.commit(value, delay, keyboard); } };
}
