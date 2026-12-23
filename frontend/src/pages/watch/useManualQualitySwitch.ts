import { useCallback, useEffect, useRef, useState } from "react";
import type Hls from "hls.js";
import { prepareManualQualityHandoff, type PreparedQualityHandoff } from "./manualQualityHandoff";
import { tNow } from "../../i18n";

type Active = { video: HTMLVideoElement | null; hls: Hls | null; attempt: number; busy: boolean; playing: boolean };
type Ports = {
  read(): Active;
  prepare(): Omit<Parameters<typeof prepareManualQualityHandoff>[0], "video" | "height" | "profile" | "signal" | "current" | "commit">;
  profile(height: number): string | null;
  alreadyPlaying(height: number): boolean;
  actualHeight: number | null;
  lock(): Promise<void>;
  persist(height: number): void;
  select(height: number, profile: string | null, sameStream: boolean): void;
  attach(position: number, height: number, profile: string | null, prepared?: PreparedQualityHandoff): Promise<boolean>;
  failed(error: unknown, foreground: boolean): void;
};

export function useManualQualitySwitch(identity: string, ports: Ports) {
  const latest = useRef(ports);
  useEffect(() => { latest.current = ports; });
  const pending = useRef<AbortController | null>(null);
  const lockInFlight = useRef(false);
  const manualMaster = useRef<{ hls: Hls; attempt: number } | null>(null);
  const expected = useRef<{ height: number; video: HTMLVideoElement; valid(): boolean; ready(): boolean } | null>(null);
  const timer = useRef<number | null>(null);
  const [notice, setNotice] = useState<number | null>(null);
  const cancelPreparation = useCallback(() => {
    pending.current?.abort();
    pending.current = null;
  }, []);
  const cancel = useCallback(() => {
    cancelPreparation();
    expected.current = null;
    if (timer.current !== null) window.clearTimeout(timer.current);
    timer.current = null;
    setNotice(null);
  }, [cancelPreparation]);
  useEffect(() => {
    cancel();
    manualMaster.current = null;
    window.addEventListener("pagehide", cancel);
    return () => { window.removeEventListener("pagehide", cancel); cancel(); };
  }, [cancel, identity]);

  const observe = (video: HTMLVideoElement) => {
    const target = expected.current;
    if (!target || target.video !== video) return;
    if (!target.valid()) { expected.current = null; return; }
    if (!target.ready() || video.videoHeight !== target.height || video.readyState < 2 || video.seeking) return;
    expected.current = null;
    if (timer.current !== null) window.clearTimeout(timer.current);
    setNotice(target.height);
    timer.current = window.setTimeout(() => { timer.current = null; setNotice(null); }, 2_600);
  };

  const change = async (height: number, viaLock = false) => {
    cancel();
    const p = latest.current;
    const initial = p.read();
    if (p.alreadyPlaying(height)) return;
    if (p.actualHeight === height && !initial.busy) {
      if (!lockInFlight.current) {
        lockInFlight.current = true;
        try { await p.lock(); }
        finally { lockInFlight.current = false; }
        latest.current.persist(height);
        return;
      }
      if (!viaLock) return;
      // viaLock 重入 = lock()→requestManual→change 委托的真实切换路径:
      // d6423574 曾把这里改成无条件 return, 使原生 HLS(无 hls.js 档位机制)
      // 下「自动模式点当前档位锁手动」永远静默 no-op(2026-11-30 审查实锤,
      // WatchPage.duration "establishes a real manual lock (native=true)")。
      // 非重入的重复点击(!viaLock)保持该提交的 no-op 守卫。
    }
    const profile = p.profile(height);
    const prepare = p.prepare();
    const video = initial.video;
    const controller = new AbortController();
    pending.current = controller;
    const stillCurrent = () => {
      const live = latest.current.read();
      return !controller.signal.aborted && live.video === video
        && live.attempt === initial.attempt && live.hls === initial.hls && !live.busy && live.playing;
    };
    const confirm = (hls: Hls | null, attempt: number, level?: number) => {
      if (!video || latest.current.actualHeight === height) return;
      expected.current = {
        height, video,
        valid: () => {
          const live = latest.current.read();
          return !controller.signal.aborted && live.attempt === attempt && live.hls === hls;
        },
        ready: () => level === undefined || hls?.currentLevel === level,
      };
    };
    const attach = async (position: number, prepared?: PreparedQualityHandoff) => {
      latest.current.select(height, profile, false);
      const ok = await latest.current.attach(position, height, profile, prepared);
      if (ok && !controller.signal.aborted) {
        const live = latest.current.read();
        confirm(live.hls, live.attempt);
      }
      return ok;
    };

    let foreground = false;
    try {
      const hls = initial.hls;
      const levels = hls?.levels ?? [];
      const level = levels.reduce((selected, variant, index) =>
        variant.height === height && (selected < 0 || variant.bitrate > levels[selected].bitrate) ? index : selected, -1);
      if (!initial.busy && hls && levels.length > 1 && level >= 0 && typeof hls.loadLevel === "number") {
        latest.current.select(height, profile, true);
        // Select future loads and retain both the current frame and buffered data.
        hls.loadLevel = level;
        manualMaster.current = { hls, attempt: initial.attempt };
        confirm(hls, initial.attempt, level);
      } else if (video && initial.playing && !initial.busy) {
        const ok = await prepareManualQualityHandoff({ ...prepare, video, height, profile,
          signal: controller.signal, current: stillCurrent,
          commit: ({ position, prepared }) => { foreground = true; return attach(position, prepared); },
        });
        if (!ok && stillCurrent()) latest.current.failed(new Error(tNow("watch.manualQuality.notReady")), false);
      } else {
        foreground = true;
        await attach(prepare.position());
      }
    } catch (error) {
      if (!controller.signal.aborted && (foreground || stillCurrent())) latest.current.failed(error, foreground);
    } finally {
      if (pending.current === controller) pending.current = null;
    }
  };
  const resumeAuto = () => {
    const live = latest.current.read();
    const lock = manualMaster.current;
    if (live.busy || !lock || lock.hls !== live.hls || lock.attempt !== live.attempt) return false;
    lock.hls.loadLevel = -1;
    manualMaster.current = null;
    return true;
  };
  return { cancel, cancelPreparation, change, observe, notice, resumeAuto };
}
