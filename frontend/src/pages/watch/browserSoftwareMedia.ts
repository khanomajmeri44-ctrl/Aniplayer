export type SoftwareMediaOutput = "mp4" | "webm";

export type SoftwareMediaRequest =
  | { kind: "open"; url: string; size: number }
  | { kind: "clip"; start: number; length: number; output: SoftwareMediaOutput };

export type SoftwareMediaResponse =
  | { kind: "ready" }
  | { kind: "clip"; data: Uint8Array<ArrayBuffer> }
  | { kind: "error" };

export function selectSoftwareMediaOutput(supports: (mime: string) => boolean): SoftwareMediaOutput | null {
  if (supports('video/mp4; codecs="avc1.42e01e, mp4a.40.2"')) return "mp4";
  if (supports('video/webm; codecs="vp8, opus"')) return "webm";
  return null;
}

export function sourceSize(contentRange: string | null): number | null {
  const matched = /^bytes 0-0\/(\d+)$/.exec(contentRange ?? "");
  const size = Number(matched?.[1]);
  return Number.isSafeInteger(size) && size > 0 ? size : null;
}
