import type { ProxySettings } from "../types";
export type ProxyDraft = Partial<Pick<ProxySettings, "enabled" | "protocol" | "host" | "username" | "ai_domains">> & {
  port?: string; password?: string; ca_pem?: string; clear_password?: boolean; clear_ca?: boolean; import_token?: string;
};
export function proxyPayload(saved: ProxySettings, draft: ProxyDraft): Record<string, unknown> {
  const result: Record<string, unknown> = {
    enabled: draft.enabled ?? saved.enabled, protocol: draft.protocol ?? saved.protocol,
    host: draft.host ?? saved.host, port: Number(draft.port ?? saved.port),
    username: draft.username ?? saved.username, ai_domains: draft.ai_domains ?? saved.ai_domains,
  };
  for (const key of ["password", "ca_pem", "clear_password", "clear_ca", "import_token"] as const) {
    if (draft[key]) result[key] = draft[key];
  }
  return result;
}
