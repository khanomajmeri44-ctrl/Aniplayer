// Called only after beginRun has validated this synthetic runtime's ownership.
export async function resetProgress(session, episode, request = (url, init) => fetch(url, init)) {
  const params = { bangumi_id: session.items[0].id, episode, file: 0 };
  const headers = { "Content-Type": "application/json", Cookie: `ab_monitor_session=${session.cookie}` };
  const put = await request(session.base + "/api/v1/watch-progress", {
    method: "PUT", signal: AbortSignal.timeout(15_000), headers, body: JSON.stringify({ ...params, position: 0, duration: 0, revision: Date.now() }),
  });
  const written = await put.json();
  if (!put.ok || written.ok === false || written.conflict) throw new Error("synthetic progress reset rejected");
  const get = await request(session.base + "/api/v1/watch-progress/item?" + new URLSearchParams(params), { headers, signal: AbortSignal.timeout(15_000) });
  const checked = await get.json();
  if (!get.ok || checked.ok === false || !checked.item || checked.item.position !== 0) throw new Error("synthetic progress reset not confirmed");
  return { episode, position: checked.item.position, confirmed: true };
}
