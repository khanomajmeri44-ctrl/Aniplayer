import { BufferSource, Input, MP4, WEBM } from "mediabunny";
import { abortable, abortableDelay } from "../../lib/abortable";
import type { BrowserTranscode, BrowserTranscodeOptions } from "./browserClientTranscode";
import { LocalTranscodePace, shouldLoadSoftwareCodec } from "./localTranscodePace";
import { videoBufferedAhead } from "../../lib/prebufferGate";
import { sourceEvent } from "./browserMediaSource";
import { selectSoftwareMediaOutput, sourceSize, type SoftwareMediaOutput, type SoftwareMediaRequest, type SoftwareMediaResponse } from "./browserSoftwareMedia";

const CLIP_SECONDS = 4;
let codecWarm = false;

function askWorker(worker: Worker, request: SoftwareMediaRequest, signal: AbortSignal) {
  return abortable(new Promise<SoftwareMediaResponse>((resolve, reject) => {
    const clean = () => {
      worker.removeEventListener("error", onError);
      worker.removeEventListener("message", onMessage);
      signal.removeEventListener("abort", clean);
    };
    const onError = () => { clean(); reject(new Error("Local codec worker failed")); };
    const onMessage = (event: MessageEvent<SoftwareMediaResponse>) => { clean(); resolve(event.data); };
    signal.throwIfAborted();
    worker.addEventListener("error", onError, { once: true });
    worker.addEventListener("message", onMessage, { once: true });
    signal.addEventListener("abort", clean, { once: true });
    try { worker.postMessage(request); } catch (error) { clean(); throw error; }
  }), signal);
}

async function clipMime(data: Uint8Array<ArrayBuffer>, output: SoftwareMediaOutput, signal: AbortSignal): Promise<string> {
  const input = new Input({ formats: [output === "mp4" ? MP4 : WEBM], source: new BufferSource(data) });
  try {
    const video = await abortable(input.getPrimaryVideoTrack(), signal);
    if (!video || !await abortable(video.getCodecParameterString(), signal)) throw new Error("Local clip contains no video");
    return await abortable(input.getMimeType(), signal);
  } finally {
    input.dispose();
  }
}

/** The dedicated worker can demux legacy containers and decode input tracks
 * without depending on native WebCodecs for the source codec. */
export async function openBrowserSoftwareTranscode(options: BrowserTranscodeOptions, startup: AbortSignal): Promise<BrowserTranscode> {
  const { video, signal } = options;
  const url = new URL(options.url, window.location.origin);
  if (url.origin !== window.location.origin || url.pathname !== "/api/video" || typeof Worker === "undefined") {
    throw new Error("Local software media unavailable");
  }
  const connection = (navigator as Navigator & { connection?: { effectiveType?: string; saveData?: boolean } }).connection;
  if (!shouldLoadSoftwareCodec(codecWarm, connection)) throw new Error("Local software codec cold download deferred");
  const output = selectSoftwareMediaOutput(mime => MediaSource.isTypeSupported(mime));
  if (!output) throw new Error("Local software media output unavailable");
  const controller = new AbortController();
  const local = controller.signal;
  const preparing = AbortSignal.any([startup, local]);
  let worker: Worker | undefined;
  let objectUrl: string | undefined;
  let attached = false;
  const failed = (reason?: unknown) => {
    if (local.aborted) return;
    close();
    if (attached) options.failed(reason);
  };
  const videoError = () => { if (objectUrl && video.src === objectUrl) failed(video.error); };
  const close = () => {
    controller.abort();
    worker?.terminate();
    signal.removeEventListener("abort", close);
    video.removeEventListener("error", videoError);
    if (objectUrl) URL.revokeObjectURL(objectUrl);
    objectUrl = undefined;
  };
  signal.throwIfAborted();
  signal.addEventListener("abort", close, { once: true });
  video.addEventListener("error", videoError);

  try {
    const response = await fetch(url, { signal: preparing, credentials: "same-origin", redirect: "error",
      headers: { Range: "bytes=0-0" } });
    const size = response.status === 206 ? sourceSize(response.headers.get("Content-Range")) : null;
    await response.body?.cancel();
    if (!size) throw new Error("Local media source does not support byte ranges");
    preparing.throwIfAborted();
    const codecWorker = new Worker(new URL("./browserSoftwareTranscode.worker.ts", import.meta.url), { type: "module" });
    worker = codecWorker;
    if ((await askWorker(codecWorker, { kind: "open", url: url.href, size }, preparing)).kind !== "ready") {
      throw new Error("Local software codec unavailable");
    }

    codecWarm = true;
    const source = new MediaSource();
    const pace = new LocalTranscodePace();
    const duration = options.duration - options.start;
    let buffer: SourceBuffer | undefined;
    const append = async (offset: number, attempt: AbortSignal) => {
      const length = Math.min(CLIP_SECONDS, duration - offset);
      const started = performance.now();
      const result = await askWorker(codecWorker, { kind: "clip", start: options.start + offset, length, output }, attempt);
      if (result.kind !== "clip") throw new Error("Local media clip unavailable");
      if (!buffer) {
        const mime = await clipMime(result.data, output, attempt);
        if (!MediaSource.isTypeSupported(mime)) throw new Error("Local media output codec unavailable");
        objectUrl = URL.createObjectURL(source);
        await sourceEvent(source, "sourceopen", attempt, () => options.attach(objectUrl!));
        buffer = source.addSourceBuffer(mime);
        source.duration = duration;
      }
      const activeBuffer = buffer;
      if (offset > 0) {
        const retainFrom = video.currentTime - 12;
        if (retainFrom > 0 && activeBuffer.buffered.length && retainFrom - activeBuffer.buffered.start(0) > 4) {
          await sourceEvent(activeBuffer, "updateend", attempt, () => activeBuffer.remove(0, retainFrom));
        }
      }
      activeBuffer.timestampOffset = offset;
      await sourceEvent(activeBuffer, "updateend", attempt, () => activeBuffer.appendBuffer(result.data));
      if (!activeBuffer.buffered.length
        || activeBuffer.buffered.end(activeBuffer.buffered.length - 1) < offset + length - 0.55) {
        throw new Error("Local media clip ended early");
      }
      if (offset + length < duration - 0.05 && (offset === 0 || (options.intendsPlayback?.() ?? !video.paused))
        && pace.observe(length, (performance.now() - started) / 1000, videoBufferedAhead(video), video.playbackRate)) {
        throw new Error("Local conversion cannot maintain playback speed");
      }
    };

    await append(0, preparing);
    preparing.throwIfAborted();
    attached = true;
    const continuePlayback = async () => {
      for (let offset = CLIP_SECONDS; offset < duration - 0.05; offset += CLIP_SECONDS) {
        while (offset - video.currentTime > 16) await abortableDelay(150, local);
        await append(offset, AbortSignal.any([local, AbortSignal.timeout(8500)]));
      }
      if (source.readyState === "open") source.endOfStream();
      codecWorker.terminate();
    };
    void continuePlayback().catch(failed);
    return { close };
  } catch (error) {
    close();
    throw error;
  }
}
