import { afterEach, describe, expect, it, vi } from "vitest";
import { abortable, abortableDelay } from "./abortable";

afterEach(() => vi.useRealTimers());

describe("abortable preparation", () => {
  it("turns a non-Error abort reason into an AbortError", async () => {
    const controller = new AbortController();
    controller.abort("superseded");
    await expect(abortable(Promise.resolve(1), controller.signal)).rejects.toMatchObject({ name: "AbortError" });
    await expect(abortableDelay(100, controller.signal)).rejects.toMatchObject({ name: "AbortError" });
  });

  it("preserves the original deadline Error", async () => {
    const controller = new AbortController();
    const deadline = new Error("Preparation deadline exceeded");
    controller.abort(deadline);
    await expect(abortable(Promise.resolve(1), controller.signal)).rejects.toBe(deadline);
    await expect(abortableDelay(100, controller.signal)).rejects.toBe(deadline);
  });

  it("observes late work rejection even when already aborted", async () => {
    const controller = new AbortController();
    controller.abort();
    let fail!: (reason: Error) => void;
    const work = new Promise<number>((_resolve, reject) => { fail = reject; });
    const pending = abortable(work, controller.signal);
    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
    fail(new Error("Late import failed"));
    await Promise.resolve();
    // Vitest also reports any unhandled rejection from the underlying work.
  });

  it("removes the pending delay on cancellation", async () => {
    vi.useFakeTimers();
    const controller = new AbortController();
    const pending = abortableDelay(1_000, controller.signal);
    controller.abort("source changed");
    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
    expect(vi.getTimerCount()).toBe(0);
  });

  it("returns uncanceled work and removes its abort listener", async () => {
    const controller = new AbortController();
    const removed = vi.spyOn(controller.signal, "removeEventListener");
    await expect(abortable(Promise.resolve(42), controller.signal)).resolves.toBe(42);
    expect(removed).toHaveBeenCalledWith("abort", expect.any(Function));
  });
});
