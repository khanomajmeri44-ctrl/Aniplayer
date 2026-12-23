import { SettingsHint } from "./SettingsHint";
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useT } from "../i18n";
import { api } from "../lib/api";

type Balance = { daily_limit: number | null; remaining: number | null; used: number; input_tokens: number; output_tokens: number };

export function AgentBalance({ owner }: { owner: string }) {
  const t = useT();
  const { data } = useQuery({
    queryKey: ["agent-balance", owner],
    queryFn: () => api<Balance>("/api/v1/agent/tokens"),
    refetchInterval: 30000,
  });
  if (data?.used == null) return null;
  return <small title={t("agent.balance.titleDetail", { input: data.input_tokens, output: data.output_tokens })}>
    {t("agent.balance.today")} {data.remaining == null ? t("agent.balance.unlimited") : t("agent.balance.remaining", { count: data.remaining.toLocaleString() })}
  </small>;
}

export function AgentBudgetEditor({ owner, actor }: { owner: string; actor: string }) {
  const t = useT();
  const client = useQueryClient();
  const [draft, edit] = useState<string>();
  const path = "/api/v1/agent/tokens/" + encodeURIComponent(owner);
  const queryKey = ["agent-budget", actor, owner];
  const { data, isError } = useQuery({ queryKey, queryFn: () => api<Balance>(path) });
  const save = useMutation({
    mutationFn: (daily_limit: number | null) => api<Balance>(path, { method: "PUT", body: JSON.stringify({ daily_limit }) }),
    onSuccess: next => {
      client.setQueryData(queryKey, next);
      void client.invalidateQueries({ queryKey: ["agent-balance", owner] });
      edit(undefined);
    },
  });
  const value = draft ?? String(data?.daily_limit ?? "");
  const valid = /^[0-9]*$/.test(value) && Number.isSafeInteger(Number(value));
  return <div className="traffic-limit-field">
    <span><b>{t("agent.budget.title")}<SettingsHint label={t("agent.budget.title")}>{t("agent.budget.hint")}</SettingsHint></b><small>{data && t("agent.budget.usedToday", { used: data.used, input: data.input_tokens, output: data.output_tokens })}</small></span>
    <input aria-label={t("agent.budget.title")} inputMode="numeric" placeholder={t("agent.balance.unlimited")} value={value}
      disabled={!data || save.isPending} onChange={event => { save.reset(); edit(event.target.value); }} />
    <button type="button" disabled={!valid || draft == null || save.isPending}
      onClick={() => save.mutate(value === "" ? null : Number(value))}>{save.isSuccess ? t("agent.budget.saved") : t("agent.budget.save")}</button>
    {(!valid || isError || save.isError) && <small role="alert">{!valid ? t("agent.budget.invalidNumber") : t("agent.budget.budgetError")}</small>}
  </div>;
}
