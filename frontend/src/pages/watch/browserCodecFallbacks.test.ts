import { beforeEach, describe, expect, it, vi } from "vitest";
import { prepareBrowserAudioCodecs, prepareBrowserVideoDecoder } from "./browserCodecFallbacks";

const codecs = vi.hoisted(() => ({
  canEncodeAudio: vi.fn(),
  registerAacEncoder: vi.fn(),
  registerAc3Decoder: vi.fn(),
  registerDtsDecoder: vi.fn(),
  registerTrueHdDecoder: vi.fn(),
  registerProresDecoder: vi.fn(),
}));
vi.mock("mediabunny", () => ({ canEncodeAudio: codecs.canEncodeAudio }));
vi.mock("@mediabunny/aac-encoder", () => ({ registerAacEncoder: codecs.registerAacEncoder }));
vi.mock("@mediabunny/ac3", () => ({ registerAc3Decoder: codecs.registerAc3Decoder }));
vi.mock("@mediabunny/dts", () => ({ registerDtsDecoder: codecs.registerDtsDecoder }));
vi.mock("@mediabunny/truehd", () => ({ registerTrueHdDecoder: codecs.registerTrueHdDecoder }));
vi.mock("@mediabunny/prores", () => ({ registerProresDecoder: codecs.registerProresDecoder }));

beforeEach(() => {
  vi.clearAllMocks();
  codecs.canEncodeAudio.mockResolvedValue(true);
});

describe("browser client conversion codecs", () => {
  it.each([
    ["ac3", codecs.registerAc3Decoder],
    ["eac3", codecs.registerAc3Decoder],
    ["dts", codecs.registerDtsDecoder],
    ["truehd", codecs.registerTrueHdDecoder],
  ] as const)("loads the %s decoder when the browser cannot decode it", async (codec, registrar) => {
    await prepareBrowserAudioCodecs({ getCodec: () => Promise.resolve(codec), canDecode: () => Promise.resolve(false) }, false);
    expect(registrar).toHaveBeenCalledOnce();
    expect(codecs.registerAacEncoder).not.toHaveBeenCalled();
  });

  it("uses native decoding when it works and loads AAC only when needed", async () => {
    codecs.canEncodeAudio.mockResolvedValue(false);
    await prepareBrowserAudioCodecs({ getCodec: () => Promise.resolve("ac3"), canDecode: () => Promise.resolve(true) }, false);
    expect(codecs.registerAc3Decoder).not.toHaveBeenCalled();
    expect(codecs.registerAacEncoder).toHaveBeenCalledOnce();
  });

  it("skips decoder and encoder probes when an AAC track can be copied", async () => {
    const track = { getCodec: vi.fn(), canDecode: vi.fn() };
    await prepareBrowserAudioCodecs(track, true);
    expect(track.getCodec).not.toHaveBeenCalled();
    expect(codecs.canEncodeAudio).not.toHaveBeenCalled();
  });

  it("loads the ProRes decoder only when the native decoder is missing", async () => {
    const getCodec = () => Promise.resolve("prores" as const);
    await prepareBrowserVideoDecoder({ getCodec, canDecode: () => Promise.resolve(true) });
    expect(codecs.registerProresDecoder).not.toHaveBeenCalled();
    await prepareBrowserVideoDecoder({ getCodec, canDecode: () => Promise.resolve(false) });
    expect(codecs.registerProresDecoder).toHaveBeenCalledOnce();
  });
});
