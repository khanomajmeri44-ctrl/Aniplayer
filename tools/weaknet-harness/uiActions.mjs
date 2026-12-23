// Exercise the React range control, never write video.currentTime directly.
export async function seekFromControls(page, seconds) {
  const slider = page.locator('input[aria-label="播放进度"]');
  await slider.evaluate((element, target) => {
    if (element.disabled) throw new Error("seek control disabled");
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
    setter.call(element, String(Math.max(Number(element.min), Math.min(Number(element.max), target))));
    element.dispatchEvent(new Event("input", { bubbles: true }));
  }, seconds);
  await slider.evaluate((element) => element.dispatchEvent(new KeyboardEvent("keyup", { key: "End", bubbles: true })));
}

export function advancingPair(previous, current) {
  return Boolean(previous && ["host", "guest"].every((role) =>
    !current[role].paused && !current[role].seeking
    && current[role].absoluteTime > previous[role].absoluteTime + .1
    && current[role].decodedFrames > previous[role].decodedFrames));
}
