// Poll from Node, not waitForFunction's in-page function compiler. Keep CSP intact.
export async function pollPage(page, predicate, argument, { timeout = 30_000, interval = 100 } = {}) {
  const deadline = Date.now() + timeout;
  do {
    const value = await page.evaluate(predicate, argument);
    if (value) return value;
    if (Date.now() >= deadline) break;
    await new Promise((resolve) => setTimeout(resolve, interval));
  } while (Date.now() <= deadline);
  throw new Error(`page predicate not satisfied within ${timeout}ms`);
}
