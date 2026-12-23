import { afterEach, expect, it, vi } from "vitest";
import { HlsRecoveryController } from "./hlsRecovery";

afterEach(() => vi.useRealTimers());
it("detach cancels native timer handles for both retry and deadline", () => {
  vi.useFakeTimers();
  const startLoad = vi.fn(), onGiveUp = vi.fn();
  const controller = new HlsRecoveryController({ startLoad, onGiveUp });
  controller.markInitSettled();
  controller.handleFatal("network", "pending");
  expect(vi.getTimerCount()).toBe(2);
  controller.detach();
  expect(vi.getTimerCount()).toBe(0);
  vi.advanceTimersByTime(100_000);
  expect(startLoad).not.toHaveBeenCalled();
  expect(onGiveUp).not.toHaveBeenCalled();
});
it("请求挂起后无第二个错误事件也在墙钟截止；自动事件不能复活终止态", () => {
  vi.useFakeTimers(); vi.setSystemTime(1_700_000_000_000);
  const startLoad = vi.fn(), onGiveUp = vi.fn();
  const controller = new HlsRecoveryController({ startLoad, onGiveUp });
  controller.markInitSettled(); controller.handleFatal("network", "hung");
  vi.advanceTimersByTime(90_000);
  expect(onGiveUp).toHaveBeenCalledTimes(1);
  const calls = startLoad.mock.calls.length;
  controller.notifyOnline(); controller.handleFatal("network", "again");
  vi.advanceTimersByTime(90_000);
  expect(startLoad).toHaveBeenCalledTimes(calls);
  controller.userRetry(); controller.notifyOnline(); vi.advanceTimersByTime(1);
  expect(startLoad).toHaveBeenCalledTimes(calls + 1);
  controller.detach();
});
it("暂停的时间不能充当稳定播放窗口", () => {
  vi.useFakeTimers(); vi.setSystemTime(1_700_000_000_000);
  const controller = new HlsRecoveryController({ startLoad: vi.fn(), onGiveUp: vi.fn() });
  controller.markInitSettled(); controller.handleFatal("network", "failure");
  vi.advanceTimersByTime(1_000); controller.notifyFragmentBuffered();
  controller.notifyInterrupted(); vi.advanceTimersByTime(35_000);
  expect(controller.notifyFragmentBuffered()).toBe("accumulate");
  for (let i = 0; i < 30; i += 1) { vi.advanceTimersByTime(1_000); controller.notifyFragmentBuffered(); }
  expect(controller.hasActiveEpisode).toBe(false);
  controller.detach();
});
