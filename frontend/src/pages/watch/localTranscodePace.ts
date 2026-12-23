type ConnectionHint = { effectiveType?: string; saveData?: boolean };

export function shouldLoadSoftwareCodec(warm: boolean, connection: ConnectionHint | undefined): boolean {
  return warm || (!connection?.saveData && !["slow-2g", "2g"].includes(connection?.effectiveType ?? ""));
}

/** Two slow outputs and insufficient runway are required to leave the local route. */
export class LocalTranscodePace {
  private slowOutputs = 0;

  observe(mediaSeconds: number, workSeconds: number, aheadSeconds: number, rate: number): boolean {
    if (mediaSeconds <= 0 || workSeconds <= 0 || rate <= 0) return false;
    this.slowOutputs = workSeconds > mediaSeconds / rate * 1.15 ? this.slowOutputs + 1 : 0;
    return this.slowOutputs >= 2 && aheadSeconds / rate < workSeconds + 0.75;
  }
}
