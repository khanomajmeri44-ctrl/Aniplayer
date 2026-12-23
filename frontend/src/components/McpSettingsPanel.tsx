import { SettingsHint } from "./SettingsHint";
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, FileJson, Globe, LoaderCircle, Pencil, Plug, Plus, Save, TestTube2, Trash2, X } from "lucide-react";
import { tNow, useT } from "../i18n";
import type { McpServerItem, McpTestResult } from "../types";
import { endpoints } from "../lib/api";
import { GlassButton } from "./Ui";
import "./McpSettingsPanel.css";

interface CustomFormState {
  editingId: string;
  id: string;
  name: string;
  transport: "streamable_http" | "sse";
  url: string;
  enabled: boolean;
  authToken: string;
  clearAuthToken: boolean;
  headersText: string;
  useProxy: boolean;
  timeoutSeconds: number;
  effect: "read" | "mutate";
  allowedToolsText: string;
  deniedToolsText: string;
}

const EMPTY_FORM: CustomFormState = {
  editingId: "",
  id: "",
  name: "",
  transport: "streamable_http",
  url: "",
  enabled: true,
  authToken: "",
  clearAuthToken: false,
  headersText: "",
  useProxy: false,
  timeoutSeconds: 25,
  effect: "read",
  allowedToolsText: "",
  deniedToolsText: "",
};

function parseHeadersText(raw: string): Record<string, string> {
  const result: Record<string, string> = {};
  for (const line of raw.split("\n")) {
    const trimmed = line.trim();
    if (!trimmed) continue;
    const sep = trimmed.indexOf(":");
    if (sep <= 0) continue;
    const key = trimmed.slice(0, sep).trim();
    const val = trimmed.slice(sep + 1).trim();
    if (key) result[key] = val;
  }
  return result;
}

function formatHeadersText(headers: Record<string, string>): string {
  return Object.entries(headers || {})
    .map(([k, v]) => `${k}: ${v}`)
    .join("\n");
}

function splitToolList(raw: string): string[] {
  return raw
    .split(/[,，\s]+/)
    .map(item => item.trim())
    .filter(Boolean);
}

export default function McpSettingsPanel() {
  const t = useT();
  const queryClient = useQueryClient();
  const mcpQuery = useQuery({
    queryKey: ["admin-mcp-servers"],
    queryFn: endpoints.mcpServers,
    staleTime: 15_000,
  });

  const builtin = mcpQuery.data?.builtin || null;
  const servers = mcpQuery.data?.servers || [];

  const [glmDraft, setGlmDraft] = useState<{
    enabled?: boolean;
    region?: "cn" | "intl" | "custom";
    url?: string;
    authToken: string;
    clearAuthToken: boolean;
    useProxy?: boolean;
  }>({ authToken: "", clearAuthToken: false });

  const [formOpen, setFormOpen] = useState(false);
  const [form, setForm] = useState<CustomFormState>(EMPTY_FORM);
  const [importOpen, setImportOpen] = useState(false);
  const [importText, setImportText] = useState("");
  const [notice, setNotice] = useState("");
  const [errorMsg, setErrorMsg] = useState("");
  const [testResults, setTestResults] = useState<Record<string, McpTestResult>>({});
  const [testingId, setTestingId] = useState("");

  const effectiveGlmEnabled = glmDraft.enabled ?? builtin?.enabled ?? false;
  const effectiveGlmRegion = glmDraft.region ?? (builtin?.region || "cn");
  const effectiveGlmUrl = glmDraft.url ?? builtin?.url ?? "https://open.bigmodel.cn/api/mcp/web_search_prime/mcp";
  const effectiveGlmProxy = glmDraft.useProxy ?? builtin?.use_proxy ?? false;

  const saveGlm = useMutation({
    mutationFn: () =>
      endpoints.saveGlmWebSearchMcp({
        enabled: effectiveGlmEnabled,
        region: effectiveGlmRegion,
        url: effectiveGlmRegion === "custom" ? effectiveGlmUrl : undefined,
        auth_token: glmDraft.authToken.trim() || undefined,
        clear_auth_token: glmDraft.clearAuthToken || undefined,
        use_proxy: effectiveGlmProxy,
      }),
    onSuccess: data => {
      queryClient.setQueryData(["admin-mcp-servers"], data);
      setGlmDraft({ authToken: "", clearAuthToken: false });
      setErrorMsg("");
      setNotice(tNow("set.mcp.savedGlm"));
    },
    onError: err => {
      setNotice("");
      setErrorMsg(err instanceof Error ? err.message : tNow("set.mcp.saveFailed"));
    },
  });

  const saveCustom = useMutation({
    mutationFn: () =>
      endpoints.saveMcpServer(
        {
          id: form.id.trim() || undefined,
          name: form.name.trim(),
          transport: form.transport,
          url: form.url.trim(),
          enabled: form.enabled,
          auth_token: form.authToken.trim() || undefined,
          clear_auth_token: form.clearAuthToken || undefined,
          headers: parseHeadersText(form.headersText),
          use_proxy: form.useProxy,
          timeout_seconds: form.timeoutSeconds,
          effect: form.effect,
          allowed_tools: splitToolList(form.allowedToolsText),
          denied_tools: splitToolList(form.deniedToolsText),
        },
        form.editingId || undefined,
      ),
    onSuccess: data => {
      queryClient.setQueryData(["admin-mcp-servers"], data);
      setForm(EMPTY_FORM);
      setFormOpen(false);
      setErrorMsg("");
      setNotice(tNow("set.mcp.savedCustom"));
    },
    onError: err => {
      setNotice("");
      setErrorMsg(err instanceof Error ? err.message : tNow("set.mcp.saveCustomFailed"));
    },
  });

  const removeCustom = useMutation({
    mutationFn: (serverId: string) => endpoints.deleteMcpServer(serverId),
    onSuccess: data => {
      queryClient.setQueryData(["admin-mcp-servers"], data);
      setErrorMsg("");
      setNotice(tNow("set.mcp.deleted"));
    },
    onError: err => {
      setNotice("");
      setErrorMsg(err instanceof Error ? err.message : tNow("set.mcp.deleteFailed"));
    },
  });

  const importJson = useMutation({
    mutationFn: () => endpoints.importMcpServersJson(importText),
    onSuccess: data => {
      queryClient.setQueryData(["admin-mcp-servers"], data);
      setImportText("");
      setImportOpen(false);
      setErrorMsg("");
      const stats = data.imported;
      setNotice(stats ? tNow("set.mcp.importedStats", { added: stats.added, updated: stats.updated }) : tNow("set.mcp.imported"));
    },
    onError: err => {
      setNotice("");
      setErrorMsg(err instanceof Error ? err.message : tNow("set.mcp.importFailed"));
    },
  });

  async function runTest(serverId: string) {
    setTestingId(serverId);
    setErrorMsg("");
    try {
      const res = await endpoints.testMcpServer(serverId);
      setTestResults(current => ({ ...current, [serverId]: res }));
      if (res.ok) {
        void queryClient.invalidateQueries({ queryKey: ["admin-mcp-servers"] });
      }
    } catch (err) {
      setTestResults(current => ({
        ...current,
        [serverId]: { ok: false, error: err instanceof Error ? err.message : tNow("set.mcp.testFailed"), tools: [] },
      }));
    } finally {
      setTestingId("");
    }
  }

  function openEdit(server: McpServerItem) {
    setForm({
      editingId: server.id,
      id: server.id,
      name: server.name,
      transport: server.transport,
      url: server.url,
      enabled: server.enabled,
      authToken: "",
      clearAuthToken: false,
      headersText: formatHeadersText(server.headers),
      useProxy: server.use_proxy,
      timeoutSeconds: server.timeout_seconds,
      effect: server.effect,
      allowedToolsText: (server.allowed_tools || []).join(", "),
      deniedToolsText: (server.denied_tools || []).join(", "),
    });
    setFormOpen(true);
    setImportOpen(false);
  }

  const glmTest = testResults.glm_web_search;

  return (
    <section id="ai-mcp" className="settings-section mcp-settings-panel" aria-label={t("set.mcp.aria")}>
      <div className="settings-section-head">
        <div>
          <h2><Plug size={18} /> {t("set.mcp.title")}<SettingsHint label={t("set.mcp.title")}>{t("set.mcp.desc")}</SettingsHint></h2>
        </div>
        <div className="mcp-head-actions">
          <GlassButton type="button" onClick={() => { setImportOpen(v => !v); setFormOpen(false); }}>
            <FileJson size={15} /> {t("set.mcp.importJsonButton")}
          </GlassButton>
          <GlassButton
            type="button"
            onClick={() => {
              setForm(EMPTY_FORM);
              setFormOpen(v => !v);
              setImportOpen(false);
            }}
          >
            <Plus size={15} /> {t("set.mcp.addMcp")}
          </GlassButton>
        </div>
      </div>

      {notice && <div className="mcp-banner ok" role="status"><Check size={14} /><span>{notice}</span><button type="button" aria-label={t("set.mcp.close")} onClick={() => setNotice("")}><X size={13} /></button></div>}
      {errorMsg && <div className="mcp-banner err" role="alert"><span>{errorMsg}</span><button type="button" aria-label={t("set.mcp.close")} onClick={() => setErrorMsg("")}><X size={13} /></button></div>}

      {/* Built-in GLM Coding Plan Web Search MCP */}
      <div className="mcp-card mcp-builtin-card">
        <div className="mcp-card-head">
          <div className="mcp-card-title">
            <Globe size={16} />
            <strong>{t("set.mcp.glmTitle")}<SettingsHint label={t("set.mcp.glmTitle")}>{t("set.help.glm")}</SettingsHint></strong>
            <span className={`mcp-pill ${builtin?.enabled ? "on" : "off"}`}>
              {builtin?.enabled ? t("set.mcp.enabled") : t("set.mcp.notEnabled")}
            </span>
            {builtin?.using_inherited_ai_key && <span className="mcp-pill info">{t("set.mcp.reuseAiKey")}</span>}
            {builtin?.auth_token_set && <span className="mcp-pill info">{t("set.mcp.independentKey")}</span>}
          </div>
          <label className="mcp-toggle">
            <input
              type="checkbox"
              checked={effectiveGlmEnabled}
              onChange={event => setGlmDraft(prev => ({ ...prev, enabled: event.target.checked }))}
            />
            <span>{t("set.mcp.enableWebSearch")}</span>
          </label>
        </div>

        <div className="mcp-grid">
          <label className="mcp-field">
            <span>{t("set.mcp.regionLabel")}</span>
            <select
              value={effectiveGlmRegion}
              onChange={event => setGlmDraft(prev => ({ ...prev, region: event.target.value as "cn" | "intl" | "custom" }))}
            >
              <option value="cn">{t("set.mcp.regionCn")}</option>
              <option value="intl">{t("set.mcp.regionIntl")}</option>
              <option value="custom">{t("set.mcp.regionCustom")}</option>
            </select>
          </label>

          {effectiveGlmRegion === "custom" && (
            <label className="mcp-field mcp-field-wide">
              <span>{t("set.mcp.customUrlLabel")}</span>
              <input
                type="url"
                value={effectiveGlmUrl}
                placeholder="https://open.bigmodel.cn/api/mcp/web_search_prime/mcp"
                onChange={event => setGlmDraft(prev => ({ ...prev, url: event.target.value }))}
              />
            </label>
          )}

          <label className="mcp-field">
            <span>{t("set.mcp.apiKeyLabel")}</span>
            <input
              type="password"
              autoComplete="off"
              value={glmDraft.authToken}
              placeholder={builtin?.auth_token_set ? t("set.mcp.keySavedPlaceholder") : t("set.mcp.keyReusePlaceholder")}
              onChange={event => setGlmDraft(prev => ({ ...prev, authToken: event.target.value, clearAuthToken: false }))}
            />
          </label>
        </div>

        <div className="mcp-row-actions">
          <label className="mcp-checkbox">
            <input
              type="checkbox"
              checked={effectiveGlmProxy}
              onChange={event => setGlmDraft(prev => ({ ...prev, useProxy: event.target.checked }))}
            />
            <span>{t("set.mcp.useProxy")}</span>
          </label>
          {builtin?.auth_token_set && (
            <label className="mcp-checkbox">
              <input
                type="checkbox"
                checked={glmDraft.clearAuthToken}
                onChange={event => setGlmDraft(prev => ({ ...prev, clearAuthToken: event.target.checked }))}
              />
              <span>{t("set.mcp.clearKey")}</span>
            </label>
          )}
          <div className="mcp-spacer" />
          <GlassButton type="button" disabled={testingId === "glm_web_search"} onClick={() => void runTest("glm_web_search")}>
            {testingId === "glm_web_search" ? <LoaderCircle size={14} className="spin" /> : <TestTube2 size={14} />}
            {t("set.mcp.testDiscover")}
          </GlassButton>
          <GlassButton type="button" disabled={saveGlm.isPending} onClick={() => saveGlm.mutate()}>
            <Save size={14} /> {t("set.mcp.saveSettings")}
          </GlassButton>
        </div>

        {glmTest && (
          <div className={`mcp-test-box ${glmTest.ok ? "ok" : "err"}`}>
            {glmTest.ok
              ? <>{t("set.mcp.connectOkTools", { ms: glmTest.latency_ms ?? 0, count: glmTest.tools.length, tools: glmTest.tools.map(tool => tool.name).join("、") || t("set.mcp.noTools") })}</>
              : <>{t("set.mcp.connectFailed", { error: glmTest.error ?? "" })}</>}
          </div>
        )}
      </div>

      {/* JSON Import Panel */}
      {importOpen && (
        <div className="mcp-card mcp-form-card">
          <strong>{t("set.mcp.importTitle")}</strong>
          <textarea
            className="mcp-json-input"
            rows={6}
            value={importText}
            placeholder={'{\n  "mcpServers": {\n    "my-server": {\n      "type": "http",\n      "url": "https://example.com/mcp",\n      "headers": { "Authorization": "Bearer YOUR_TOKEN" }\n    }\n  }\n}'}
            onChange={event => setImportText(event.target.value)}
          />
          <div className="mcp-row-actions">
            <div className="mcp-spacer" />
            <GlassButton type="button" onClick={() => setImportOpen(false)}>{t("set.mcp.cancel")}</GlassButton>
            <GlassButton type="button" disabled={!importText.trim() || importJson.isPending} onClick={() => importJson.mutate()}>
              {t("set.mcp.importServers")}
            </GlassButton>
          </div>
        </div>
      )}

      {/* Custom Server Create / Edit Form */}
      {formOpen && (
        <form
          className="mcp-card mcp-form-card"
          onSubmit={event => {
            event.preventDefault();
            saveCustom.mutate();
          }}
        >
          <strong>{form.editingId ? t("set.mcp.editServer", { id: form.editingId }) : t("set.mcp.addServer")}</strong>
          <div className="mcp-grid">
            <label className="mcp-field">
              <span>{t("set.mcp.nameLabel")}</span>
              <input required value={form.name} placeholder={t("set.mcp.namePlaceholder")} onChange={e => setForm(f => ({ ...f, name: e.target.value }))} />
            </label>
            <label className="mcp-field">
              <span>{t("set.mcp.idLabel")}</span>
              <input disabled={!!form.editingId} value={form.id} placeholder={t("set.mcp.idPlaceholder")} onChange={e => setForm(f => ({ ...f, id: e.target.value }))} />
            </label>
            <label className="mcp-field">
              <span>{t("set.mcp.transportLabel")}</span>
              <select value={form.transport} onChange={e => setForm(f => ({ ...f, transport: e.target.value as "streamable_http" | "sse" }))}>
                <option value="streamable_http">{t("set.mcp.transportStreamable")}</option>
                <option value="sse">{t("set.mcp.transportSse")}</option>
              </select>
            </label>
            <label className="mcp-field">
              <span>{t("set.mcp.effectLabel")}<SettingsHint label={t("set.mcp.effectLabel")}>{t("set.help.mcpEffect")}</SettingsHint></span>
              <select value={form.effect} onChange={e => setForm(f => ({ ...f, effect: e.target.value as "read" | "mutate" }))}>
                <option value="read">{t("set.mcp.effectRead")}</option>
                <option value="mutate">{t("set.mcp.effectMutate")}</option>
              </select>
            </label>
            <label className="mcp-field mcp-field-wide">
              <span>{t("set.mcp.urlLabel")}</span>
              <input required type="url" value={form.url} placeholder="https://example.com/mcp" onChange={e => setForm(f => ({ ...f, url: e.target.value }))} />
            </label>
            <label className="mcp-field">
              <span>{t("set.mcp.tokenLabel")}</span>
              <input type="password" autoComplete="off" value={form.authToken} placeholder={form.editingId ? t("set.mcp.tokenKeepPlaceholder") : t("set.mcp.tokenOptionalPlaceholder")} onChange={e => setForm(f => ({ ...f, authToken: e.target.value, clearAuthToken: false }))} />
            </label>
            <label className="mcp-field">
              <span>{t("set.mcp.timeoutLabel")}<SettingsHint label={t("set.mcp.timeoutLabel")}>{t("set.help.timeout")}</SettingsHint></span>
              <input type="number" min={5} max={90} value={form.timeoutSeconds} onChange={e => setForm(f => ({ ...f, timeoutSeconds: Number(e.target.value) || 25 }))} />
            </label>
            <label className="mcp-field">
              <span>{t("set.mcp.allowedLabel")}<SettingsHint label={t("set.mcp.allowedLabel")}>{t("set.help.allowTools")}</SettingsHint></span>
              <input value={form.allowedToolsText} placeholder="search, get_doc" onChange={e => setForm(f => ({ ...f, allowedToolsText: e.target.value }))} />
            </label>
            <label className="mcp-field">
              <span>{t("set.mcp.deniedLabel")}<SettingsHint label={t("set.mcp.deniedLabel")}>{t("set.help.denyTools")}</SettingsHint></span>
              <input value={form.deniedToolsText} placeholder="dangerous_tool" onChange={e => setForm(f => ({ ...f, deniedToolsText: e.target.value }))} />
            </label>
            <label className="mcp-field mcp-field-wide">
              <span>{t("set.mcp.headersLabel")}</span>
              <textarea rows={2} value={form.headersText} placeholder="X-Custom-Header: value" onChange={e => setForm(f => ({ ...f, headersText: e.target.value }))} />
            </label>
          </div>
          <div className="mcp-row-actions">
            <label className="mcp-checkbox">
              <input type="checkbox" checked={form.enabled} onChange={e => setForm(f => ({ ...f, enabled: e.target.checked }))} />
              <span>{t("set.mcp.enable")}</span>
            </label>
            <label className="mcp-checkbox">
              <input type="checkbox" checked={form.useProxy} onChange={e => setForm(f => ({ ...f, useProxy: e.target.checked }))} />
              <span>{t("set.mcp.useProxy")}</span>
            </label>
            {form.editingId && (
              <label className="mcp-checkbox">
                <input type="checkbox" checked={form.clearAuthToken} onChange={e => setForm(f => ({ ...f, clearAuthToken: e.target.checked }))} />
                <span>{t("set.mcp.clearToken")}</span>
              </label>
            )}
            <div className="mcp-spacer" />
            <GlassButton type="button" onClick={() => setFormOpen(false)}>{t("set.mcp.cancel")}</GlassButton>
            <GlassButton type="submit" disabled={saveCustom.isPending}>{t("set.mcp.saveServer")}</GlassButton>
          </div>
        </form>
      )}

      {/* Custom Servers List */}
      <div className="mcp-server-list">
        {servers.length === 0 ? (
          <p className="mcp-empty">{t("set.mcp.empty")}</p>
        ) : (
          servers.map(server => {
            const test = testResults[server.id];
            const tools = test?.ok ? test.tools : server.cached_tools || [];
            return (
              <article key={server.id} className="mcp-card mcp-server-row">
                <div className="mcp-card-head">
                  <div className="mcp-card-title">
                    <strong>{server.name}</strong>
                    <code>{server.id}</code>
                    <span className={`mcp-pill ${server.enabled ? "on" : "off"}`}>{server.enabled ? t("set.mcp.enabled") : t("set.mcp.disabledState")}</span>
                    <span className="mcp-pill info">{server.transport === "sse" ? "SSE" : "Streamable HTTP"}</span>
                    <span className="mcp-pill info">{server.effect === "mutate" ? t("set.mcp.effectMutateShort") : t("set.mcp.effectReadShort")}</span>
                    {server.auth_token_set && <span className="mcp-pill info">{t("set.mcp.tokenSet")}</span>}
                  </div>
                  <div className="mcp-item-actions">
                    <GlassButton type="button" disabled={testingId === server.id} onClick={() => void runTest(server.id)}>
                      {testingId === server.id ? <LoaderCircle size={13} className="spin" /> : <TestTube2 size={13} />} {t("set.mcp.test")}
                    </GlassButton>
                    <GlassButton type="button" onClick={() => openEdit(server)}><Pencil size={13} /> {t("set.mcp.edit")}</GlassButton>
                    <GlassButton type="button" disabled={removeCustom.isPending} onClick={() => removeCustom.mutate(server.id)}><Trash2 size={13} /> {t("set.mcp.delete")}</GlassButton>
                  </div>
                </div>
                <div className="mcp-server-url">{server.url}</div>
                {tools.length > 0 && (
                  <div className="mcp-tool-pills">
                    {tools.slice(0, 12).map(tool => (
                      <span key={tool.name} title={tool.description}>{tool.name}</span>
                    ))}
                  </div>
                )}
                {test && (
                  <div className={`mcp-test-box ${test.ok ? "ok" : "err"}`}>
                    {test.ok ? t("set.mcp.connectOkCount", { ms: test.latency_ms ?? 0, count: test.tools.length }) : t("set.mcp.testFailedWith", { error: test.error ?? "" })}
                  </div>
                )}
              </article>
            );
          })
        )}
      </div>
    </section>
  );
}
