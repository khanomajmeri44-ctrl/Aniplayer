import { useCallback, useEffect, useRef, useState, type RefObject, type MouseEvent as ReactMouseEvent, type PointerEvent as ReactPointerEvent } from 'react';
import { fullscreenPresentation, shouldRotatePlayer } from '../../lib/playerLayout';
import { isNativeMediaSource, isShortcutInput, PLAYER_HOLD_DELAY, PLAYER_HOLD_RATE, PLAYER_HOLD_SKIP_SECONDS, PLAYER_HOLD_TICK_MS, PLAYER_SEEK_STEP, PLAYER_VOLUME_STEP, queuedShortcutSeekTarget, shortcutSeekTarget, shortcutVolume } from '../../lib/playerShortcuts';
import { tNow, type TranslateFn } from '../../i18n';

/** 快进 HUD 的两种速率：键盘/原生直连跳秒用 PLAYER_HOLD_RATE，触屏倍速用 2。 */
const GESTURE_FAST_FORWARD_RATES = [PLAYER_HOLD_RATE, '2'] as const;

/** 结构化判定：HUD 文本是否为快进提示（长按/手势共用样式标记）。
 * 替代跨文件对 HUD 文本做 includes("快进") 匹配——文案键化后在非中文语言下依然成立。 */
export function hudIndicatesFastForward(text: string, translate: TranslateFn = tNow): boolean {
  return GESTURE_FAST_FORWARD_RATES.some(rate => text === translate('watch.interactions.hudFastForward', { rate }));
}

export type MenuName = "subtitles" | "danmaku" | "danmu-style" | "danmu-send" | "sources" | "quality" | "speed";
type KeyboardActions = {
  togglePlay: () => void;
  toggleFullscreen: () => void;
  toggleDanmaku: () => void;
  seekBy: (delta: number) => void;
};

type KeyboardFastForward = {
  video: HTMLVideoElement;
  timer: number | null;
  active: boolean;
  previousRate: number;
  wasPaused: boolean;
  skipMode: boolean;
  tick: number | null;
};

type TouchGesture = {
  video: HTMLVideoElement;
  pointerId: number;
  startX: number;
  startY: number;
  initialVolume: number;
  initialBrightness: number;
  previousRate: number;
  moved: boolean;
  longActive: boolean;
  wasPaused: boolean;
  longTimer: number | null;
  skipMode: boolean;
  tick: number | null;
};

type WebkitFullscreenDocument = Document & {
  webkitFullscreenEnabled?: boolean;
  webkitFullscreenElement?: Element | null;
  webkitExitFullscreen?: () => Promise<void> | void;
};

type WebkitFullscreenElement = HTMLElement & {
  webkitRequestFullscreen?: () => Promise<void> | void;
};

function currentNativeFullscreenElement(): Element | null {
  const doc = document as WebkitFullscreenDocument;
  return doc.fullscreenElement ?? doc.webkitFullscreenElement ?? null;
}

function isNativeFullscreenSupported(theater: HTMLDivElement | null): boolean {
  if (!theater) return false;
  const doc = document as WebkitFullscreenDocument;
  const el = theater as WebkitFullscreenElement;
  const enabled = doc.fullscreenEnabled ?? doc.webkitFullscreenEnabled ?? false;
  return Boolean(enabled && (typeof el.requestFullscreen === "function" || typeof el.webkitRequestFullscreen === "function"));
}

export function mobileGesturePoint(
  clientX: number,
  clientY: number,
  rect: Pick<DOMRect, "left" | "top" | "width" | "height">,
  rotated: boolean,
): { x: number; y: number; width: number; height: number } {
  const screenX = clientX - rect.left;
  const screenY = clientY - rect.top;
  if (!rotated) return { x: screenX, y: screenY, width: rect.width, height: rect.height };
  return {
    x: screenY,
    y: rect.width - screenX,
    width: rect.height,
    height: rect.width,
  };
}

type Ports = {
  identity: string;
  video: RefObject<HTMLVideoElement | null>;
  theater: RefObject<HTMLDivElement | null>;
  role: () => 'host' | 'guest' | null;
  loading: () => boolean;
  intent: () => boolean;
  updateIntent: (value: boolean) => void;
  recover: () => void;
  rememberAudio: (volume: number, muted: boolean) => void;
  togglePlay: () => void;
  toggleDanmaku: () => void;
  position: () => number;
  duration: () => number;
  seekResume: (value: boolean) => void;
  previewSeek: (target: number) => void;
  commitSeek: (target: number, delay: number, shortcut: boolean) => void;
};

/** Owns input transactions, controls, temporary speed and fullscreen. Source
 * retirement cancels input work without issuing a command to its successor. */
export function useWatchPlayerInteractions(ports: Ports) {
  const live = useRef(ports);
  useEffect(() => { live.current = ports; });
  const { identity, video: videoRef, theater: theaterRef } = ports;
  const updatePlaybackIntent = useCallback((value: boolean) => live.current.updateIntent(value), []);
  const rememberAudio = useCallback((volume: number, muted: boolean) => live.current.rememberAudio(volume, muted), []);
  const togglePlay = () => live.current.togglePlay();
  const toggleDanmaku = () => live.current.toggleDanmaku();
  const currentPlaybackPosition = () => live.current.position();
  const previewSeek = (target: number) => live.current.previewSeek(target);
  const commitSeek = (target: number, delay: number, shortcut: boolean) => live.current.commitSeek(target, delay, shortcut);
  const keyboardSeekTargetRef = useRef<number | null>(null);
  const fullscreenGeneration = useRef(0);
  const disposed = useRef(false);
  const [controls, setControls] = useState(true);
  const [openMenu, setOpenMenu] = useState<MenuName | null>(null);
  const [fullscreen, setFullscreen] = useState(false);
  const [softFullscreen, setSoftFullscreen] = useState(false);
  const softFullscreenRef = useRef(false);
  const [webLandscape, setWebLandscape] = useState(false);
  const [brightness, setBrightness] = useState(1);
  const [gestureHud, setGestureHud] = useState('');
  const hideTimer = useRef<number | null>(null);
  const controlsRef = useRef(true);
  const controlsHeldRef = useRef(false);
  const openMenuRef = useRef<MenuName | null>(null);
  const clickTimer = useRef<number | null>(null);
  const mobileTapTimer = useRef<number | null>(null);
  const suppressClickTimer = useRef<number | null>(null);
  const lastMobileTap = useRef(0);
  const suppressClick = useRef(false);
  const touchGesture = useRef<TouchGesture | null>(null);
  const gestureHudTimer = useRef<number | null>(null);
  const keyboardActionsRef = useRef<KeyboardActions | null>(null);
  const keyboardFastForwardRef = useRef<KeyboardFastForward | null>(null);
  const showControls = useCallback(() => {
    controlsRef.current = true;
    setControls(true);
    if (hideTimer.current) window.clearTimeout(hideTimer.current);
    hideTimer.current = null;
    if (controlsHeldRef.current || openMenuRef.current) return;
    hideTimer.current = window.setTimeout(() => {
      controlsRef.current = false;
      setControls(false);
      setOpenMenu(null);
    }, 2400);
  }, []);

  const hideControls = useCallback(() => {
    if (hideTimer.current) window.clearTimeout(hideTimer.current);
    hideTimer.current = null;
    controlsRef.current = false;
    setControls(false);
    setOpenMenu(null);
  }, []);

  const holdControls = useCallback(() => {
    controlsHeldRef.current = true;
    controlsRef.current = true;
    setControls(true);
    if (hideTimer.current) window.clearTimeout(hideTimer.current);
    hideTimer.current = null;
  }, []);

  const releaseControls = useCallback(() => {
    controlsHeldRef.current = false;
    if (!openMenuRef.current) showControls();
  }, [showControls]);

  useEffect(() => {
    openMenuRef.current = openMenu;
    if (openMenu) {
      controlsRef.current = true;
      setControls(true);
      if (hideTimer.current) window.clearTimeout(hideTimer.current);
      hideTimer.current = null;
    } else if (!controlsHeldRef.current) {
      showControls();
    }
  }, [openMenu, showControls]);

  const isMobileGesture = () => window.matchMedia("(max-width:760px), (pointer:coarse)").matches;
  // 桌面浏览器即使窗口较窄(<=760px，如分屏/侧栏打开)也应进入系统原生全屏，
  // 仅在无精细鼠标悬停能力的触屏移动设备上默认走窗口内软全屏。
  const isTouchOnlyFullscreen = () =>
    !window.matchMedia("(hover:hover) and (pointer:fine)").matches &&
    window.matchMedia("(max-width:760px), (pointer:coarse)").matches;

  const showGestureHud = useCallback((message: string, linger = false) => {
    setGestureHud(message);
    if (gestureHudTimer.current) window.clearTimeout(gestureHudTimer.current);
    if (linger) gestureHudTimer.current = window.setTimeout(() => setGestureHud(""), 700);
  }, []);

  useEffect(() => {
    const updateLayout = () => {
      if (!softFullscreenRef.current) return;
      setWebLandscape(shouldRotatePlayer(window.innerWidth, window.innerHeight, isMobileGesture()));
    };
    window.addEventListener("resize", updateLayout);
    window.addEventListener("orientationchange", updateLayout);
    return () => {
      window.removeEventListener("resize", updateLayout);
      window.removeEventListener("orientationchange", updateLayout);
    };
  }, []);

  const closeDanmuComposerMenu = useCallback(() => {
    setOpenMenu(menu => menu === "danmu-send" || menu === "danmu-style" ? null : menu);
  }, []);

  useEffect(() => {
    const syncNativeFullscreen = () => {
      const nativeFullscreen = currentNativeFullscreenElement() === theaterRef.current;
      setFullscreen(nativeFullscreen || softFullscreenRef.current);
      closeDanmuComposerMenu();
      if (nativeFullscreen) {
        controlsRef.current = true;
        setControls(true);
      }
    };
    document.addEventListener("fullscreenchange", syncNativeFullscreen);
    document.addEventListener("webkitfullscreenchange", syncNativeFullscreen);
    return () => {
      document.removeEventListener("fullscreenchange", syncNativeFullscreen);
      document.removeEventListener("webkitfullscreenchange", syncNativeFullscreen);
    };
  }, [closeDanmuComposerMenu, theaterRef]);

  const isPlayerChrome = (target: EventTarget | null) =>
    target instanceof Element && Boolean(target.closest(".modern-controls,.control-popover,.center-play,.player-error,.danmaku-match-panel,.danmaku-toast,.watch-room-button"));

  const handleSurfaceClick = (event: ReactMouseEvent<HTMLDivElement>) => {
    if (isPlayerChrome(event.target)) return;
    if (suppressClick.current) {
      suppressClick.current = false;
      return;
    }
    if (isMobileGesture()) {
      const now = Date.now();
      if (now - lastMobileTap.current <= 320) {
        if (mobileTapTimer.current) window.clearTimeout(mobileTapTimer.current);
        mobileTapTimer.current = null;
        lastMobileTap.current = 0;
        void togglePlay();
      } else {
        lastMobileTap.current = now;
        if (mobileTapTimer.current) window.clearTimeout(mobileTapTimer.current);
        mobileTapTimer.current = window.setTimeout(() => {
          mobileTapTimer.current = null;
          lastMobileTap.current = 0;
          if (controlsRef.current) hideControls();
          else showControls();
        }, 320);
      }
      return;
    }
    if (clickTimer.current) window.clearTimeout(clickTimer.current);
    clickTimer.current = window.setTimeout(() => {
      clickTimer.current = null;
      void togglePlay();
    }, 260);
  };

  const handleSurfaceDoubleClick = (event: ReactMouseEvent<HTMLDivElement>) => {
    if (isPlayerChrome(event.target)) return;
    if (clickTimer.current) {
      window.clearTimeout(clickTimer.current);
      clickTimer.current = null;
    }
    if (isMobileGesture()) return;
    toggleFullscreen();
  };

  const enterSoftFullscreen = () => {
    if (softFullscreenRef.current) return;
    setWebLandscape(shouldRotatePlayer(window.innerWidth, window.innerHeight, true));
    softFullscreenRef.current = true;
    closeDanmuComposerMenu();
    setSoftFullscreen(true);
    setFullscreen(true);
    document.documentElement.classList.add("player-soft-fullscreen");
    showControls();
  };

  const exitSoftFullscreen = useCallback(() => {
    if (!softFullscreenRef.current) return;
    softFullscreenRef.current = false;
    closeDanmuComposerMenu();
    setSoftFullscreen(false);
    setFullscreen(false);
    document.documentElement.classList.remove("player-soft-fullscreen");
    setWebLandscape(false);
  }, [closeDanmuComposerMenu]);

  const toggleFullscreen = async () => {
    const generation = ++fullscreenGeneration.current;
    const theater = theaterRef.current;
    // 已经处于窗口内软全屏时，无论当前窗口宽度如何变化都应优先退出软全屏，避免状态卡死或叠层。
    if (softFullscreenRef.current) {
      exitSoftFullscreen();
      return;
    }

    if (currentNativeFullscreenElement()) {
      const doc = document as WebkitFullscreenDocument;
      try {
        if (typeof doc.exitFullscreen === "function") await doc.exitFullscreen();
        else if (typeof doc.webkitExitFullscreen === "function") await doc.webkitExitFullscreen();
      } catch { /* Browser rejected exit; retain current presentation. */ }
      return;
    }

    const presentation = fullscreenPresentation(isTouchOnlyFullscreen(), isNativeFullscreenSupported(theater));
    if (presentation === "soft") {
      enterSoftFullscreen();
      return;
    }

    const el = theater as WebkitFullscreenElement;
    try {
      if (typeof el.requestFullscreen === "function") {
        try {
          await el.requestFullscreen({ navigationUI: "hide" });
        } catch (err) {
          // 部分浏览器不支持 FullscreenOptions（如 navigationUI）或带参调用被拒绝，先退回无参原生全屏。
          if (err instanceof TypeError || !currentNativeFullscreenElement()) {
            await el.requestFullscreen();
          } else {
            throw err;
          }
        }
      } else if (typeof el.webkitRequestFullscreen === "function") {
        await el.webkitRequestFullscreen();
      }
    } catch {
      // Some embedded browsers reject native fullscreen even after a user gesture.
      if (!disposed.current && generation === fullscreenGeneration.current && !currentNativeFullscreenElement()) {
        enterSoftFullscreen();
      }
    }
  };

  useEffect(() => {
    keyboardActionsRef.current = {
      togglePlay: () => { void togglePlay(); },
      toggleFullscreen: () => { void toggleFullscreen(); },
      toggleDanmaku: () => { void toggleDanmaku(); },
      seekBy: (delta: number) => {
        if (live.current.role() === "guest") {
          showGestureHud(tNow('watch.interactions.guestSeekDenied'), true);
          return;
        }
        const video = videoRef.current;
        if (!video) return;
        const absoluteCurrent = currentPlaybackPosition();
        const target = queuedShortcutSeekTarget(
          keyboardSeekTargetRef.current,
          absoluteCurrent,
          live.current.duration(),
          delta,
        );
        keyboardSeekTargetRef.current = target;
        live.current.seekResume(live.current.intent() || !video.paused);
        previewSeek(target);
        // 立即提交让画面在按键手势内开始跳转；连按由
        // keyboardSeekTargetRef 累积目标，不依赖防抖等待。
        commitSeek(target, 0, true);
        showGestureHud(tNow('watch.interactions.seekSeconds', { delta: `${delta > 0 ? "+" : ""}${delta}` }), true);
        showControls();
      },
    };
  });

  useEffect(() => {
    const isDesktop = () => window.matchMedia("(hover:hover) and (pointer:fine) and (min-width:761px)").matches;

    const releaseFastForward = () => {
      const state = keyboardFastForwardRef.current;
      keyboardFastForwardRef.current = null;
      if (!state) return;
      if (state.timer !== null) window.clearTimeout(state.timer);
      if (state.tick !== null) window.clearInterval(state.tick);
      if (!state.active) {
        keyboardActionsRef.current?.seekBy(PLAYER_SEEK_STEP);
        return;
      }
      const video = state.video;
      if (!state.skipMode) video.playbackRate = state.previousRate;
      if (state.wasPaused) {
        updatePlaybackIntent(false);
        video.pause();
      }
      showGestureHud(tNow('watch.interactions.resumeRate', { rate: state.previousRate }), true);
    };

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && softFullscreenRef.current) {
        event.preventDefault();
        exitSoftFullscreen();
        return;
      }
      if (!isDesktop() || event.altKey || event.ctrlKey || event.metaKey || isShortcutInput(event.target)) return;
      if (document.querySelector(".modal-backdrop")) return;
      const actions = keyboardActionsRef.current;
      const video = videoRef.current;
      if (!actions || !video) return;

      if (event.key === "ArrowRight") {
        event.preventDefault();
        if (event.repeat || keyboardFastForwardRef.current || live.current.role() === "guest") {
          if (live.current.role() === "guest" && !event.repeat) actions.seekBy(PLAYER_SEEK_STEP);
          return;
        }
        const state: KeyboardFastForward = {
          video,
          timer: null,
          active: false,
          previousRate: video.playbackRate || 1,
          wasPaused: video.paused,
          skipMode: false,
          tick: null,
        };
        state.timer = window.setTimeout(() => {
          if (keyboardFastForwardRef.current !== state || live.current.role() === "guest") return;
          state.active = true;
          updatePlaybackIntent(true);
          if (isNativeMediaSource(video)) {
            // 原生直连源: playbackRate 2.5 会把带宽需求抬到 2.5× 码率导致
            // 缓冲排空; 改为周期向前跳秒, 画面照常快进且带宽需求 ~1×。
            state.skipMode = true;
            state.tick = window.setInterval(() => {
              video.currentTime = shortcutSeekTarget(video.currentTime, video.duration, PLAYER_HOLD_SKIP_SECONDS);
            }, PLAYER_HOLD_TICK_MS);
            if (!live.current.loading()) live.current.recover();
          } else {
            video.playbackRate = PLAYER_HOLD_RATE;
            if (!live.current.loading()) live.current.recover();
          }
          showGestureHud(tNow('watch.interactions.hudFastForward', { rate: PLAYER_HOLD_RATE }));
          showControls();
        }, PLAYER_HOLD_DELAY);
        keyboardFastForwardRef.current = state;
        return;
      }

      if (event.repeat) return;
      if (event.code === "Space") {
        event.preventDefault();
        actions.togglePlay();
      } else if (event.key === "f" || event.key === "F") {
        event.preventDefault();
        actions.toggleFullscreen();
      } else if (event.key === "d" || event.key === "D") {
        event.preventDefault();
        actions.toggleDanmaku();
      } else if (event.key === "m" || event.key === "M") {
        event.preventDefault();
        if (video.muted && video.volume === 0) video.volume = 0.5;
        video.muted = !video.muted;
        rememberAudio(video.volume, video.muted);
        showGestureHud(video.muted ? tNow('watch.interactions.muted') : tNow('watch.interactions.unmuted'), true);
        showControls();
      } else if (event.key === "ArrowLeft") {
        event.preventDefault();
        actions.seekBy(-PLAYER_SEEK_STEP);
      } else if (event.key === "ArrowUp" || event.key === "ArrowDown") {
        event.preventDefault();
        const delta = event.key === "ArrowUp" ? PLAYER_VOLUME_STEP : -PLAYER_VOLUME_STEP;
        video.volume = shortcutVolume(video.muted ? 0 : video.volume, delta);
        video.muted = false;
        rememberAudio(video.volume, false);
        showGestureHud(tNow('watch.interactions.volume', { value: Math.round(video.volume * 100) }), true);
        showControls();
      }
    };

    const onKeyUp = (event: KeyboardEvent) => {
      if (event.key !== "ArrowRight" || !keyboardFastForwardRef.current) return;
      event.preventDefault();
      releaseFastForward();
    };

    const onBlur = () => {
      const state = keyboardFastForwardRef.current;
      if (!state) return;
      if (!state.active) {
        if (state.timer !== null) window.clearTimeout(state.timer);
        keyboardFastForwardRef.current = null;
        return;
      }
      releaseFastForward();
    };

    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("keyup", onKeyUp);
    window.addEventListener("blur", onBlur);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("keyup", onKeyUp);
      window.removeEventListener("blur", onBlur);
      const state = keyboardFastForwardRef.current;
      if (state?.timer != null) window.clearTimeout(state.timer);
      if (state?.tick != null) window.clearInterval(state.tick);
      if (state?.active && !state.skipMode) state.video.playbackRate = state.previousRate;
      keyboardFastForwardRef.current = null;
    };
  }, [exitSoftFullscreen, identity, rememberAudio, showControls, showGestureHud, updatePlaybackIntent, videoRef]);

  const handleGestureStart = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (!isMobileGesture() || isPlayerChrome(event.target) || event.pointerType === "mouse") return;
    const video = videoRef.current;
    if (!video || touchGesture.current) return;
    const gesture: TouchGesture = {
      video,
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      initialVolume: video.muted ? 0 : video.volume,
      initialBrightness: brightness,
      previousRate: video.playbackRate || 1,
      moved: false,
      longActive: false,
      wasPaused: video.paused,
      longTimer: null,
      skipMode: false,
      tick: null,
    };
    if (live.current.role() !== "guest") {
      gesture.longTimer = window.setTimeout(() => {
        if (touchGesture.current !== gesture || gesture.moved) return;
        gesture.longActive = true;
        if (mobileTapTimer.current) window.clearTimeout(mobileTapTimer.current);
        mobileTapTimer.current = null;
        lastMobileTap.current = 0;
        updatePlaybackIntent(true);
        if (isNativeMediaSource(video)) {
          // 原生直连源: 与键盘长按同款跳秒模式, 避免 2x 倍速耗尽缓冲。
          gesture.skipMode = true;
          gesture.tick = window.setInterval(() => {
            video.currentTime = shortcutSeekTarget(video.currentTime, video.duration, PLAYER_HOLD_SKIP_SECONDS);
          }, PLAYER_HOLD_TICK_MS);
        } else {
          video.playbackRate = 2;
        }
        live.current.recover();
        showGestureHud(tNow('watch.interactions.hudFastForward', { rate: gesture.skipMode ? PLAYER_HOLD_RATE : "2" }));
      }, 520);
    }
    touchGesture.current = gesture;
    try { event.currentTarget.setPointerCapture?.(event.pointerId); } catch { /* Synthetic or canceled pointers need no capture. */ }
  };

  const handleGestureMove = (event: ReactPointerEvent<HTMLDivElement>) => {
    const gesture = touchGesture.current;
    const theater = theaterRef.current;
    const video = videoRef.current;
    if (!gesture || !theater || !video || gesture.pointerId !== event.pointerId || gesture.longActive) return;
    const rect = theater.getBoundingClientRect();
    const start = mobileGesturePoint(gesture.startX, gesture.startY, rect, webLandscape);
    const point = mobileGesturePoint(event.clientX, event.clientY, rect, webLandscape);
    const dx = point.x - start.x;
    const dy = point.y - start.y;
    if (!gesture.moved && (Math.abs(dy) < 12 || Math.abs(dy) <= Math.abs(dx))) return;
    gesture.moved = true;
    if (gesture.longTimer) window.clearTimeout(gesture.longTimer);
    const delta = -dy / Math.max(180, point.height) * 1.25;
    if (start.x >= point.width / 2) {
      const nextVolume = Math.max(0, Math.min(1, gesture.initialVolume + delta));
      video.volume = nextVolume;
      video.muted = false;
      rememberAudio(nextVolume, false);
      showGestureHud(tNow('watch.interactions.volume', { value: Math.round(nextVolume * 100) }));
    } else {
      const nextBrightness = Math.max(0.35, Math.min(1.5, gesture.initialBrightness + delta));
      setBrightness(nextBrightness);
      showGestureHud(tNow('watch.interactions.brightness', { value: Math.round(nextBrightness * 100) }));
    }
    event.preventDefault();
  };

  const stopTouchGesture = useCallback((pointerId?: number) => {
    const gesture = touchGesture.current;
    if (!gesture || (pointerId !== undefined && gesture.pointerId !== pointerId)) return;
    if (gesture.longTimer) window.clearTimeout(gesture.longTimer);
    if (gesture.tick !== null) window.clearInterval(gesture.tick);
    const video = gesture.video;
    if (gesture.longActive && video) {
      if (!gesture.skipMode) video.playbackRate = gesture.previousRate;
      if (gesture.wasPaused) {
        updatePlaybackIntent(false);
        video.pause();
      }
    }
    if (gesture.moved || gesture.longActive) {
      if (gestureHudTimer.current) window.clearTimeout(gestureHudTimer.current);
      gestureHudTimer.current = window.setTimeout(() => setGestureHud(""), 700);
      suppressClick.current = true;
      if (suppressClickTimer.current) window.clearTimeout(suppressClickTimer.current);
      suppressClickTimer.current = window.setTimeout(() => {
        suppressClick.current = false;
        suppressClickTimer.current = null;
      }, 0);
    }
    touchGesture.current = null;
  }, [updatePlaybackIntent]);

  const finishGesture = (event: ReactPointerEvent<HTMLDivElement>) => {
    stopTouchGesture(event.pointerId);
    try { event.currentTarget.releasePointerCapture?.(event.pointerId); } catch { /* Pointer capture may already be released. */ }
  };

  useEffect(() => {
    const stop = () => stopTouchGesture();
    const onVisibility = () => { if (document.visibilityState !== "visible") stop(); };
    window.addEventListener("blur", stop);
    window.addEventListener("orientationchange", stop);
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      window.removeEventListener("blur", stop);
      window.removeEventListener("orientationchange", stop);
      document.removeEventListener("visibilitychange", onVisibility);
      const gesture = touchGesture.current;
      if (gesture?.longTimer != null) window.clearTimeout(gesture.longTimer);
      if (gesture?.tick != null) window.clearInterval(gesture.tick);
      if (gesture?.longActive && !gesture.skipMode) gesture.video.playbackRate = gesture.previousRate;
      touchGesture.current = null;
    };
  }, [identity, stopTouchGesture]);


  useEffect(() => {
    disposed.current = false;
    return () => {
      disposed.current = true;
      document.documentElement.classList.remove('player-soft-fullscreen');
    };
  }, []);
  useEffect(() => {
    fullscreenGeneration.current++;
    controlsHeldRef.current = false;
    openMenuRef.current = null;
    setOpenMenu(null);
    showControls();
    setGestureHud('');
    return () => {
      for (const timer of [hideTimer, clickTimer, mobileTapTimer, suppressClickTimer, gestureHudTimer]) {
        if (timer.current !== null) window.clearTimeout(timer.current);
        timer.current = null;
      }
      keyboardSeekTargetRef.current = null;
      lastMobileTap.current = 0;
      suppressClick.current = false;
    };
  }, [identity, showControls]);
  return { controls, openMenu, setOpenMenu, showControls, hideControls, holdControls, releaseControls,
    showGestureHud, fullscreen, softFullscreen, webLandscape, brightness, gestureHud, toggleFullscreen,
    handleSurfaceClick, handleSurfaceDoubleClick, handleGestureStart, handleGestureMove, finishGesture, stopTouchGesture,
    isMobileGesture, clearKeyboard: () => { keyboardSeekTargetRef.current = null; } };
}
