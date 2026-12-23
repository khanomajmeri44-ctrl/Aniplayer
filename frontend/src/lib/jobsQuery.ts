import { queryOptions, type QueryClient } from "@tanstack/react-query";
import { endpoints } from "./api";
import { i18nStore } from "../i18n";
import type { Job } from "../types";

export const jobsQueryKey = (userId: string) => ["jobs", String(userId)] as const;
export function jobsPollingInterval(jobs?: ReadonlyArray<{ status: string }>, eventsLive = false): number | false {
  if (eventsLive) return false;
  return jobs?.some((job) => ["queued", "running", "canceling"].includes(job.status)) ? 3000 : 30000;
}
export function jobsQueryOptions(userId: string, client: QueryClient) {
  const key = jobsQueryKey(userId);
  return queryOptions({
    queryKey: key,
    queryFn: async ({ signal }) => {
      const before = client.getQueryState(key)?.dataUpdateCount;
      const data = await endpoints.jobs(signal);
      signal.throwIfAborted();
      const current = client.getQueryState<{ ok: boolean; jobs: Job[] }>(key);
      // A jobs event received during this GET is newer than its snapshot.
      return current?.data !== undefined && current.dataUpdateCount !== before ? current.data : data;
    },
    staleTime: 2000,
  });
}
export function connectJobEvents(client: QueryClient, userId: string, onLive: (healthy: boolean) => void) {
  onLive(false);
  let source: EventSource;
  // EventSource 无法带自定义头：语言经 ui_locale 查询参数传递（任务载荷本身
  // 语言中立——消息键+参数，SSE 连接在切语时无需重连）。
  try { source = new EventSource(`/api/v1/events?ui_locale=${encodeURIComponent(i18nStore.locale)}`); } catch { onLive(false); return () => {}; }
  let active = true;
  source.addEventListener("jobs", (event) => {
    if (!active) return;
    try {
      const jobs = JSON.parse((event as MessageEvent<string>).data) as Job[];
      if (!Array.isArray(jobs) || jobs.some((job) => !job || typeof job.id !== "string" || typeof job.status !== "string")) throw new Error("invalid jobs event");
      client.setQueryData(jobsQueryKey(userId), { ok: true, jobs });
      onLive(true);
    } catch { onLive(false); }
  });
  const disconnected = () => { if (active) onLive(false); };
  source.addEventListener("error", disconnected);
  source.addEventListener("close", disconnected);
  return () => { active = false; source.close(); };
}
