import { canEncodeAudio, type InputAudioTrack, type InputVideoTrack } from "mediabunny";

const audioDecoders = {
  ac3: async () => (await import("@mediabunny/ac3")).registerAc3Decoder(),
  eac3: async () => (await import("@mediabunny/ac3")).registerAc3Decoder(),
  dts: async () => (await import("@mediabunny/dts")).registerDtsDecoder(),
  truehd: async () => (await import("@mediabunny/truehd")).registerTrueHdDecoder(),
};

export async function prepareBrowserVideoDecoder(track: Pick<InputVideoTrack, "getCodec" | "canDecode">): Promise<void> {
  if (await track.getCodec() === "prores" && !await track.canDecode()) {
    (await import("@mediabunny/prores")).registerProresDecoder();
  }
}

export async function prepareBrowserAudioCodecs(track: Pick<InputAudioTrack, "getCodec" | "canDecode">, mayCopyAudio: boolean): Promise<void> {
  if (mayCopyAudio) return;
  const codec = await track.getCodec();
  const load = codec && Object.hasOwn(audioDecoders, codec)
    ? audioDecoders[codec as keyof typeof audioDecoders] : undefined;
  if (load && !await track.canDecode()) await load();
  if (!await canEncodeAudio("aac")) (await import("@mediabunny/aac-encoder")).registerAacEncoder();
}
