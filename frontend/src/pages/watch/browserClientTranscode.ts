import { sourceEvent } from "./browserMediaSource";
import { abortable, abortableDelay } from "../../lib/abortable";
import { videoBufferedAhead } from "../../lib/prebufferGate";
import { LocalTranscodePace } from "./localTranscodePace";
import { prepareBrowserAudioCodecs, prepareBrowserVideoDecoder } from "./browserCodecFallbacks";

export type BrowserTranscode = { close: () => void };
export type BrowserTranscodeOptions = {
  video: HTMLVideoElement;
  url: string;
  start: number;
  duration: number;
  signal: AbortSignal;
  intendsPlayback?(): boolean;
  attach(url: string): void;
  failed(reason?: unknown): void;
};

export async function openBrowserClientTranscode(options: BrowserTranscodeOptions): Promise<BrowserTranscode> {
  if (typeof MediaSource === "undefined") throw new Error("Local media output unavailable");
  const startup = AbortSignal.any([options.signal, AbortSignal.timeout(12000)]);
  if (window.isSecureContext && typeof VideoDecoder !== "undefined" && typeof VideoEncoder !== "undefined") {
    try {
      return await openNativeBrowserTranscode(options);
    } catch {
      startup.throwIfAborted();
    }
  }
  const { openBrowserSoftwareTranscode } = await abortable(import("./browserSoftwareTranscode"), startup);
  return openBrowserSoftwareTranscode(options, startup);
}

/** Decode and encode incrementally. SourceBuffer pressure throttles the
 * encoder, and only a small sliding window stays resident. */
async function openNativeBrowserTranscode(options: BrowserTranscodeOptions): Promise<BrowserTranscode> {
  const { video, signal } = options;
  const mediaUrl = new URL(options.url, window.location.origin);
  if (mediaUrl.origin !== window.location.origin) throw new Error("Local media must be same-origin");
  const controller = new AbortController(), local = controller.signal;
  let cancelConversion: (() => void) | undefined;
  let objectUrl: string | undefined;
  let fail: ((error: unknown) => void) | undefined;
  const mediaError = () => { if (objectUrl && video.src === objectUrl) fail?.(video.error); };
  const close = () => {
    controller.abort();
    signal.removeEventListener("abort", close);
    video.removeEventListener("error", mediaError);
    cancelConversion?.();
    if (objectUrl) URL.revokeObjectURL(objectUrl);
    objectUrl = undefined;
  };
  signal.throwIfAborted();
  signal.addEventListener("abort", close, { once: true });
  const timer = window.setTimeout(() => controller.abort(new DOMException("Local encoding was too slow", "TimeoutError")), 8000);
  try {
    const { Input, UrlSource, MATROSKA, MP4, QTFF, WEBM, MPEG_TS, Output, Mp4OutputFormat,
      AppendOnlyStreamTarget, Conversion, QUALITY_HIGH } = await abortable(import("mediabunny"), local);
    const input = new Input({ formats: [MATROSKA, MP4, QTFF, WEBM, MPEG_TS], source: new UrlSource(mediaUrl, {
      requestInit: { credentials: "same-origin", redirect: "error" }, getRetryDelay: () => null,
      maxCacheSize: 16 * 1024 * 1024, handleUnhandledError: error => fail?.(error),
    }) });
    cancelConversion = () => input.dispose();
    const [primaryVideo, primaryAudio] = await abortable(Promise.all([
      input.getPrimaryVideoTrack(), input.getPrimaryAudioTrack(),
    ]), local);
    if (!primaryVideo) throw new Error("Local video track unavailable");

    const [videoCodec, audioCodec] = await abortable(Promise.all([
      primaryVideo.getCodecParameterString(), primaryAudio?.getCodecParameterString(),
    ]), local);
    // Packet copy can advance a nonzero trim to the next keyframe. Re-encode
    // such trims to keep the requested picture and the absolute clock aligned.
    const copyVideo = options.start === 0 && !!videoCodec && /^avc[13]\.(42|4d|58|64)/i.test(videoCodec)
      && MediaSource.isTypeSupported(`video/mp4; codecs="${videoCodec}"`);
    const copyAudio = !!audioCodec && /^mp4a\.40\./i.test(audioCodec)
      && MediaSource.isTypeSupported(`audio/mp4; codecs="${audioCodec}"`);

    await abortable(Promise.all([
      copyVideo ? undefined : prepareBrowserVideoDecoder(primaryVideo),
      primaryAudio && prepareBrowserAudioCodecs(primaryAudio, copyAudio),
    ]), local);

    let firstReady!: () => void, firstFailed!: (error: unknown) => void;
    let playable = false;
    const firstFrame = new Promise<void>((resolve, reject) => { firstReady = resolve; firstFailed = reject; });
    fail = error => {
      if (local.aborted) return;
      if (!playable) { firstFailed(error); return; }
      close();
      options.failed(error);
    };
    void firstFrame.catch(() => undefined);
    video.addEventListener("error", mediaError);
    const source = new MediaSource();
    let sourceBuffer: SourceBuffer | undefined;
    const pace = new LocalTranscodePace();
    let lastFrontier = 0, sampledAt = performance.now();
    const output = new Output({
      format: new Mp4OutputFormat({ fastStart: "fragmented", minimumFragmentDuration: 1 }),
      target: new AppendOnlyStreamTarget(new WritableStream<Uint8Array<ArrayBuffer>>({
        async write(chunk) {
          local.throwIfAborted();
          if (!sourceBuffer) {
            // Fragmented MP4 publishes its initialization bytes once the
            // codec descriptions are available.
            const mime = await abortable(output.getMimeType(), local);
            if (!MediaSource.isTypeSupported(mime)) throw new Error("Local output codec unavailable");
            objectUrl = URL.createObjectURL(source);
            await sourceEvent(source, "sourceopen", local, () => options.attach(objectUrl!));
            sourceBuffer = source.addSourceBuffer(mime);
            source.duration = options.duration - options.start;
          }
          const buffer = sourceBuffer;
          while (playable && videoBufferedAhead(video) > 24) {
            const waiting = performance.now();
            await abortableDelay(200, local);
            sampledAt += performance.now() - waiting;
          }
          const removeBefore = video.currentTime - 12;
          if (removeBefore > 0 && buffer.buffered.length && removeBefore - buffer.buffered.start(0) > 4) {
            await sourceEvent(buffer, "updateend", local, () => buffer.remove(0, removeBefore));
          }
          await sourceEvent(buffer, "updateend", local, () => buffer.appendBuffer(chunk));
          const frontier = buffer.buffered.length ? buffer.buffered.end(buffer.buffered.length - 1) : 0;
          if (frontier - lastFrontier >= 0.8) {
            const now = performance.now();
            const behind = playable && (options.intendsPlayback?.() ?? !video.paused)
              && pace.observe(frontier - lastFrontier, (now - sampledAt) / 1000, videoBufferedAhead(video), video.playbackRate);
            lastFrontier = frontier;
            sampledAt = now;
            if (behind && frontier + 0.7 < options.duration - options.start) {
              throw new Error("Local conversion cannot maintain playback speed");
            }
          }
          if (!playable && buffer.buffered.length && buffer.buffered.start(0) <= 0.25 && buffer.buffered.end(0) >= 1.95) {
            playable = true;
            firstReady();
          }
        },
      })),
    });
    const conversion = await abortable(Conversion.init({
      input, output, tracks: "primary", trim: { start: options.start }, showWarnings: false, tags: {},
      video: copyVideo ? { codec: "avc" } : { codec: "avc", bitrate: QUALITY_HIGH, keyFrameInterval: 1 },
      audio: copyAudio ? { codec: "aac" } : { codec: "aac", bitrate: 192_000 },
    }), local);
    cancelConversion = () => { input.dispose(); void conversion.cancel().catch(() => undefined); };
    if (!conversion.isValid || !conversion.utilizedTracks.includes(primaryVideo)
      || (primaryAudio && !conversion.utilizedTracks.includes(primaryAudio))) throw new Error("Local conversion cannot retain the primary tracks");
    void conversion.execute().then(() => {
      const buffered = sourceBuffer?.buffered;
      if (!buffered?.length || buffered.end(buffered.length - 1) < options.duration - options.start - 0.7) {
        throw new Error("Local media ended before the expected video boundary");
      }
      if (source.readyState === "open") source.endOfStream();
      if (!playable) { playable = true; firstReady(); }
      input.dispose();
    }).catch(fail);
    await abortable(firstFrame, local);
    local.throwIfAborted();
    return { close };
  } catch (error) {
    close();
    throw error;
  } finally {
    window.clearTimeout(timer);
  }
}
