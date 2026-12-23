import { ABR_REQUEST_HISTORY_LIMIT, ABR_REQUEST_LIMIT } from "./measuredAbrConfig";

export type AbrDecisionState = "pending" | "requested" | "presented" | "superseded" | "cancelled" | "not-observed";
export type AbrPresentationEvidence = "frag-changed" | "frame";

export type AbrTargetObservation = {
  at: number; wallAt: number; attachmentId: number; epoch: number;
  recipeId: string; renditionId: string; level: number; height: number; kbps: number; kind: string;
};
export type AbrRequestObservation = {
  at: number; wallAt: number; attachmentId: number; epoch: number;
  level: number; fragSn: number | null; partIndex: number | null; attempt: number;
  start: boolean; end?: boolean;
};
export type AbrPresentationObservation = {
  at: number; wallAt: number; attachmentId: number; epoch: number;
  level: number; decoderHeight: number; fragSn: number | null;
  evidence?: AbrPresentationEvidence; appliedLevel?: number | null;
};
export type AbrRequestRecord = {
  at: number; endAt: number | null; level: number;
  fragSn: number | null; partIndex: number | null; attempt: number;
};
export type AbrDecisionRecord = {
  decisionId: number; attachmentId: number; epoch: number; recipeId: string;
  renditionId: string; level: number; height: number; kbps: number; kind: string;
  decisionAt: number; decisionWallAt: number; lastObservedAt: number;
  state: AbrDecisionState; terminalReason: string | null;
  requests: AbrRequestRecord[]; firstRequestAt: number | null;
  presentedAt: number | null; presentationRequestAt: number | null;
  presentationEvidence: AbrPresentationEvidence | null; appliedLevel: number | null;
};
export type AbrTimelineSummary = {
  decisions: number; presented: number; pending: number; requested: number;
  superseded: number; cancelled: number; notObserved: number;
  switchCount: number; authorityMismatches: number;
  decisionToRequestMs: number | null; requestToPresentedMs: number | null;
  decisionToPresentedMs: number | null; pendingAgeMs: number | null;
  lastDecision: AbrDecisionRecord | null; lastPresented: AbrDecisionRecord | null;
  evidence: AbrPresentationEvidence | null;
};

function copyDecision(decision: AbrDecisionRecord | null): AbrDecisionRecord | null {
  return decision === null ? null : { ...decision, requests: decision.requests.map(request => ({ ...request })) };
}

/** Pure observation timeline. It never chooses, requests or presents media.
 * A decision starts only when the target rendition changes; budget and
 * throughput updates keep the same decisionId/decisionAt. */
export class DecisionTimeline {
  private current: AbrDecisionRecord | null = null;
  private nextId = 1;
  private closed = { presented: 0, superseded: 0, cancelled: 0, notObserved: 0 };
  private lastPresented: AbrDecisionRecord | null = null;
  private lastClosed: AbrDecisionRecord | null = null;
  private lastTargetRenditionId: string | null = null;
  private history: AbrRequestRecord[] = [];
  private switches = 0;
  private mismatches = 0;

  get currentDecision(): AbrDecisionRecord | null { return this.current; }

  observeTarget(input: AbrTargetObservation): AbrDecisionRecord | null {
    const current = this.current;
    if (!Number.isFinite(input.at) || !Number.isFinite(input.wallAt) || !input.renditionId) return current;
    if (current && (current.attachmentId !== input.attachmentId || current.epoch !== input.epoch)) {
      this.close(current.state === "presented" ? "presented" : "cancelled", "lifecycle");
    }
    const live = this.current;
    if (live && live.renditionId === input.renditionId) {
      live.level = input.level; live.height = input.height; live.kbps = input.kbps;
      live.recipeId = input.recipeId; live.lastObservedAt = input.at;
      this.lastTargetRenditionId = input.renditionId;
      return live;
    }
    if (live) {
      this.close(live.state === "presented" ? "presented" : "superseded",
        live.state === "presented" ? null : "target-change");
    }
    const changedTarget = this.lastTargetRenditionId !== null && this.lastTargetRenditionId !== input.renditionId;
    const record: AbrDecisionRecord = {
      decisionId: this.nextId++, attachmentId: input.attachmentId, epoch: input.epoch,
      recipeId: input.recipeId, renditionId: input.renditionId, level: input.level,
      height: input.height, kbps: input.kbps, kind: input.kind,
      decisionAt: input.at, decisionWallAt: input.wallAt, lastObservedAt: input.at,
      state: "pending", terminalReason: null, requests: [], firstRequestAt: null,
      presentedAt: null, presentationRequestAt: null, presentationEvidence: null, appliedLevel: null,
    };
    this.current = record;
    this.history = [];
    this.lastTargetRenditionId = input.renditionId;
    if (changedTarget) this.switches += 1;
    return record;
  }

  private completedRequest(input: AbrPresentationObservation): AbrRequestRecord | null {
    const match = (rows: readonly AbrRequestRecord[]): AbrRequestRecord | null => {
      for (let index = rows.length - 1; index >= 0; index -= 1) {
        const row = rows[index];
        if (row.endAt !== null && Number.isFinite(row.endAt) && row.endAt <= input.at
          && (input.fragSn === null || row.fragSn === input.fragSn)) return row;
      }
      return null;
    };
    // The exported window is intentionally small; the completion index keeps
    // early fragments addressable after deep prefetching evicts them.
    return match(this.current?.requests ?? []) ?? match(this.history);
  }

  observeRequest(input: AbrRequestObservation): AbrDecisionRecord | null {
    const current = this.current;
    if (!current || current.attachmentId !== input.attachmentId || current.epoch !== input.epoch
      || input.level !== current.level || !Number.isFinite(input.at)) return null;
    if (input.start) {
      const duplicate = current.requests.some(request => request.at === input.at
        && request.fragSn === input.fragSn && request.partIndex === input.partIndex
        && request.attempt === input.attempt);
      if (!duplicate) {
        const record: AbrRequestRecord = { at: input.at, endAt: input.end ? input.at : null, level: input.level,
          fragSn: input.fragSn, partIndex: input.partIndex, attempt: input.attempt };
        current.requests.push(record);
        this.history.push(record);
        if (current.requests.length > ABR_REQUEST_LIMIT) current.requests.splice(0, current.requests.length - ABR_REQUEST_LIMIT);
        if (this.history.length > ABR_REQUEST_HISTORY_LIMIT) {
          this.history.splice(0, this.history.length - ABR_REQUEST_HISTORY_LIMIT);
        }
      }
      if (current.firstRequestAt === null || input.at < current.firstRequestAt) current.firstRequestAt = input.at;
      if (current.state === "pending") current.state = "requested";
    } else if (input.end) {
      const matches = (rows: readonly AbrRequestRecord[]) => [...rows].reverse().find(row => row.endAt === null
        && row.fragSn === input.fragSn && row.partIndex === input.partIndex && row.attempt === input.attempt);
      const request = matches(current.requests) ?? matches(this.history);
      if (request) request.endAt = input.at;
    }
    return current;
  }

  observePresented(input: AbrPresentationObservation): AbrDecisionRecord | null {
    const current = this.current;
    if (!current || current.attachmentId !== input.attachmentId || current.epoch !== input.epoch
      || input.level !== current.level || !Number.isFinite(input.at)) return null;
    if (input.decoderHeight > 0 && current.height > 0 && input.decoderHeight !== current.height) return null;
    if (current.presentedAt === null) {
      // A presentation must be backed by a fragment whose download finished
      // at or before this observation; an in-flight request is never evidence.
      const request = this.completedRequest(input);
      if (!request) return null;
      current.presentedAt = input.at;
      current.presentationRequestAt = request.at;
      current.presentationEvidence = input.evidence ?? "frag-changed";
      current.appliedLevel = input.appliedLevel ?? input.level;
      current.state = "presented";
      this.closed.presented += 1;
      this.lastPresented = current;
    } else if (input.evidence === "frame" && current.presentationEvidence === "frag-changed"
      && (input.fragSn === null || this.completedRequest(input) !== null)) {
      current.presentationEvidence = "frame";
    }
    return current;
  }

  observeLevelSwitch(level: number): void {
    if (this.current && this.current.state === "requested" && level !== this.current.level) this.mismatches += 1;
  }

  lifecycle(kind: string): void {
    if (!this.current || kind === "pause") return;
    this.close(this.current.state === "presented" ? "presented" : "cancelled", kind);
  }

  endAttachment(reason: string, terminal: "cancelled" | "not-observed" = "not-observed"): void {
    if (!this.current) return;
    this.close(this.current.state === "presented" ? "presented" : terminal, reason);
  }

  summary(now = Number.NaN): AbrTimelineSummary {
    const current = this.current;
    const last = current ?? this.lastClosed;
    const presented = this.lastPresented;
    const firstRequest = presented?.firstRequestAt ?? null;
    const presentationRequest = presented?.presentationRequestAt ?? null;
    return {
      decisions: this.nextId - 1,
      presented: this.closed.presented,
      pending: current?.state === "pending" ? 1 : 0,
      requested: current?.state === "requested" ? 1 : 0,
      superseded: this.closed.superseded,
      cancelled: this.closed.cancelled,
      notObserved: this.closed.notObserved,
      switchCount: this.switches,
      authorityMismatches: this.mismatches,
      decisionToRequestMs: presented && firstRequest !== null ? Math.max(0, firstRequest - presented.decisionAt) : null,
      requestToPresentedMs: presented && presentationRequest !== null && presented.presentedAt !== null
        ? Math.max(0, presented.presentedAt - presentationRequest) : null,
      decisionToPresentedMs: presented && presented.presentedAt !== null
        ? Math.max(0, presented.presentedAt - presented.decisionAt) : null,
      pendingAgeMs: current && (current.state === "pending" || current.state === "requested") && Number.isFinite(now)
        ? Math.max(0, now - current.decisionAt) : null,
      lastDecision: copyDecision(last),
      lastPresented: copyDecision(presented),
      evidence: presented?.presentationEvidence ?? null,
    };
  }

  reset(): void {
    this.current = null; this.nextId = 1;
    this.closed = { presented: 0, superseded: 0, cancelled: 0, notObserved: 0 };
    this.lastPresented = null; this.lastClosed = null;
    this.lastTargetRenditionId = null; this.history = [];
    this.switches = 0; this.mismatches = 0;
  }

  private close(state: AbrDecisionState, reason: string | null): void {
    const current = this.current;
    if (!current) return;
    current.state = state;
    current.terminalReason = reason;
    if (state === "superseded") this.closed.superseded += 1;
    else if (state === "cancelled") this.closed.cancelled += 1;
    else if (state === "not-observed") this.closed.notObserved += 1;
    this.lastClosed = current;
    this.current = null;
  }
}
