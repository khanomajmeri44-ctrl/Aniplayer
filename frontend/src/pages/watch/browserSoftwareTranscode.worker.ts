import createFFmpegCore from "@ffmpeg/core";
import wasmUrl from "@ffmpeg/core/wasm?url";
import type { SoftwareMediaRequest, SoftwareMediaResponse } from "./browserSoftwareMedia";

const scope = self as unknown as {
  onmessage: ((event: MessageEvent<SoftwareMediaRequest>) => void) | null;
  postMessage(message: SoftwareMediaResponse, transfer?: Transferable[]): void;
};

const BLOCK_BYTES = 512 * 1024;
const OUTPUT_LIMIT = 24 * 1024 * 1024;

/** WORKERFS uses a synchronous Blob-like reader. Each slice reads only the
 * source blocks needed by FFmpeg's demuxer, including random seeks. */
class RangeFile {
  private readonly blocks = new Map<number, Uint8Array<ArrayBuffer>>();

  constructor(private readonly url: URL, readonly size: number) {}

  slice(start: number, end: number): Blob {
    const pieces: BlobPart[] = [];
    for (let position = start; position < Math.min(end, this.size);) {
      const offset = Math.floor(position / BLOCK_BYTES) * BLOCK_BYTES;
      const block = this.block(offset);
      const next = Math.min(end, offset + block.length);
      pieces.push(block.subarray(position - offset, next - offset));
      position = next;
    }
    return new Blob(pieces);
  }

  private block(start: number): Uint8Array<ArrayBuffer> {
    const existing = this.blocks.get(start);
    if (existing) {
      this.blocks.delete(start);
      this.blocks.set(start, existing);
      return existing;
    }
    const end = Math.min(start + BLOCK_BYTES, this.size) - 1;
    const request = new XMLHttpRequest();
    request.open("GET", this.url.href, false);
    request.responseType = "arraybuffer";
    request.setRequestHeader("Range", `bytes=${start}-${end}`);
    request.send();
    if (request.status !== 206 || request.responseURL !== this.url.href
      || request.getResponseHeader("Content-Range") !== `bytes ${start}-${end}/${this.size}`
      || !(request.response instanceof ArrayBuffer) || request.response.byteLength !== end - start + 1) {
      throw new Error("Local media byte range unavailable");
    }
    const block = new Uint8Array(request.response);
    this.blocks.set(start, block);
    if (this.blocks.size > 12) this.blocks.delete(this.blocks.keys().next().value!);
    return block;
  }
}

let core: Awaited<ReturnType<typeof createFFmpegCore>> | null = null;
let open = false;

async function handle(message: SoftwareMediaRequest): Promise<void> {
  if (message.kind === "open") {
    const url = new URL(message.url);
    if (open || url.origin !== self.location.origin || url.pathname !== "/api/video"
      || !Number.isSafeInteger(message.size) || message.size <= 0) throw new Error("Invalid local media source");
    open = true;
    core = await createFFmpegCore({
      mainScriptUrlOrBlob: `local-codec#${btoa(JSON.stringify({ wasmURL: new URL(wasmUrl, self.location.href).href }))}`,
    });
    core.FS.mkdir("/input");
    core.FS.mount(core.FS.filesystems.WORKERFS, {
      blobs: [{ name: "source", data: new RangeFile(url, message.size) }],
    }, "/input");
    scope.postMessage({ kind: "ready" });
    return;
  }
  if (!core || !Number.isFinite(message.start) || message.start < 0
    || !Number.isFinite(message.length) || message.length <= 0 || message.length > 4
    || (message.output !== "mp4" && message.output !== "webm")) throw new Error("Invalid local media clip");
  const output = `/clip.${message.output}`;
  const codecs = message.output === "mp4"
    ? ["-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-crf", "20", "-c:a", "aac",
      "-movflags", "+empty_moov+default_base_moof+frag_keyframe"]
    : ["-c:v", "libvpx", "-deadline", "realtime", "-cpu-used", "6", "-crf", "16", "-b:v", "4M",
      "-c:a", "libopus", "-live", "1"];
  try {
    const result = core.exec(
      "-loglevel", "error", "-abort_on", "empty_output_stream", "-protocol_whitelist", "file",
      "-ss", message.start.toFixed(4), "-i", "/input/source", "-t", message.length.toFixed(4),
      "-map", "0:v:0", "-map", "0:a:0?", "-map_metadata", "-1", "-map_chapters", "-1",
      "-sn", "-dn", "-pix_fmt", "yuv420p", "-b:a", "192k",
      ...codecs, "-fs", String(OUTPUT_LIMIT), output,
    );
    if (result !== 0 || core.FS.stat(output).size >= OUTPUT_LIMIT) throw new Error("Local media clip conversion failed");
    const data = core.FS.readFile(output);
    scope.postMessage({ kind: "clip", data }, [data.buffer]);
  } finally {
    core.reset();
    if (core.FS.analyzePath(output).exists) core.FS.unlink(output);
  }
}

scope.onmessage = event => {
  void handle(event.data).catch(() => scope.postMessage({ kind: "error" }));
};
