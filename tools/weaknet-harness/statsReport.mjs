export const statsKinds = ["start", "recovery", "continuous-10min", "auto-bandwidth-step"];
export function statsReport(rows, count, selectedKinds, metadata = {}) {
  const profileIds = metadata.profileIds ?? ["3M", "1.5M", "0.8M"];
  const planned = [];
  for (const kind of selectedKinds) {
    if (["start", "recovery"].includes(kind)) {
      for (const profile of profileIds) for (let sample = 1; sample <= count; sample++) planned.push({ kind, profile, sample });
    } else planned.push({ kind, profile: kind === "continuous-10min" ? "1.5M" : "5-0.8-5M", sample: 1 });
  }
  const id = (r) => `${r.kind}:${r.profile}:${r.sample}`;
  const present = new Set(rows.map(id));
  const missingSamples = planned.filter((r) => !present.has(id(r)));
  const expected = new Set(planned.map(id));
  const invalidRows = rows.length - present.size + rows.filter((r) => !expected.has(id(r))).length;
  const quantile = (values, q) => values.length ? [...values].sort((a, b) => a - b)[Math.ceil(values.length * q) - 1] : null;
  const summaries = ["start", "recovery"].flatMap((kind) => ["3M", "1.5M", "0.8M"].map((profile) => {
    const samples = rows.filter((r) => r.kind === kind && r.profile === profile);
    const values = samples.map((r) => r[kind === "start" ? "firstFrameMs" : "recoveryMs"]).filter(Number.isFinite);
    return { kind, profile, total: samples.length, passed: samples.filter((r) => r.ok).length, failed: samples.filter((r) => !r.ok).length, timedSamples: values.length, p50Ms: quantile(values, .5), p95Ms: quantile(values, .95) };
  }));
  const completedPlan = missingSamples.length === 0 && invalidRows === 0;
  return { ...metadata, selectedKinds, sampleCountPerProfile: count, plannedCount: planned.length, recordedCount: rows.length,
    completedPlan, completeSuite: completedPlan && statsKinds.every((k) => selectedKinds.includes(k)) && ["3M", "1.5M", "0.8M"].every((p) => profileIds.includes(p)), acceptanceSampleSize: count >= 20,
    failedCount: rows.filter((r) => !r.ok).length, invalidRows, missingSamples, summaries, rows };
}
