/** Secondary data starts after playback can advance, while paused/error entry
 * and explicit interest in details still get a bounded, usable page. */
export class PlaybackDataGate {
  private opened = false;
  private canceled = false;
  private fallback: ReturnType<typeof setTimeout>;
  private settle: ReturnType<typeof setTimeout> | null = null;

  constructor(private readonly load: () => void) {
    this.fallback = setTimeout(() => this.open(), 10_000);
  }
  prepared(wantsPlayback: boolean): void {
    if (this.opened || this.canceled) return;
    if (this.settle !== null) clearTimeout(this.settle);
    this.settle = null;
    if (wantsPlayback) {
      // Prepared metadata is not advancing playback. Comments must not fill
      // transport slots while a slow source is still trying to start.
      clearTimeout(this.fallback);
    } else this.settle = setTimeout(() => this.open(), 350);
  }
  advanced(): void {
    if (this.opened || this.canceled || this.settle !== null) return;
    clearTimeout(this.fallback);
    this.settle = setTimeout(() => this.open(), 1500);
  }
  demand(): void { this.open(); }
  cancel(): void {
    this.canceled = true;
    clearTimeout(this.fallback);
    if (this.settle !== null) clearTimeout(this.settle);
  }
  private open(): void {
    if (this.opened || this.canceled) return;
    this.opened = true;
    clearTimeout(this.fallback);
    if (this.settle !== null) clearTimeout(this.settle);
    this.load();
  }
}
