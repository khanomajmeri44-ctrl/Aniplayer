// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

const zxing = vi.hoisted(() => {
  let release: ((controls: { stop: () => void }) => void) | null = null;
  const decode = vi.fn(() => new Promise<{ stop: () => void }>((resolve) => { release = resolve; }));
  return { decode, release: (controls: { stop: () => void }) => release?.(controls) };
});

vi.mock("@zxing/browser", () => ({
  BrowserQRCodeReader: class {
    decodeFromConstraints() { return zxing.decode(); }
  },
}));

import { QrScannerModal } from "./QrLogin";

let root: Root;
let host: HTMLDivElement;

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("isSecureContext", true);
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia: vi.fn() } });
  zxing.decode.mockClear();
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => { root.unmount(); await Promise.resolve(); });
  host.remove();
  delete (navigator as unknown as { mediaDevices?: unknown }).mediaDevices;
  vi.unstubAllGlobals();
});

it("stops camera controls that resolve after the scanner modal closed", async () => {
  await act(async () => {
    root.render(createElement(QrScannerModal, { onClose: () => undefined }));
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  expect(zxing.decode).toHaveBeenCalledOnce();
  await act(async () => { root.unmount(); await Promise.resolve(); });
  const stop = vi.fn();
  await act(async () => { zxing.release({ stop }); await Promise.resolve(); });
  expect(stop).toHaveBeenCalledOnce();
});
