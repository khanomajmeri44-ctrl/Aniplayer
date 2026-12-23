type SeekTarget = { value: number; keyboard: boolean };
type SeekPorts = {
  preview(value: number): void;
  apply(value: number, keyboard: boolean): Promise<void>;
  settled(keyboard: boolean): void;
  failed(error: unknown): void;
};

/** A preview owns the clock until it is committed or cancelled. Blur and
 * capture loss finish the same transaction as pointerup/keyup, exactly once. */
export class SeekPreview {
  private sequence = 0;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private draft: SeekTarget | null = null;
  private pending: SeekTarget | null = null;
  private keyboard = false;
  constructor(private readonly ports: SeekPorts) {}

  preview(value: number): void {
    this.clearTimer();
    this.sequence++;
    this.pending = null;
    this.draft = { value, keyboard: this.keyboard };
    this.ports.preview(value);
  }

  commit(value: number, delay = 220, keyboard = false): void {
    this.clearTimer();
    const sequence = ++this.sequence;
    this.keyboard ||= keyboard;
    const clearKeyboard = this.keyboard;
    this.draft = null;
    this.pending = { value, keyboard };
    this.ports.preview(value);
    const run = () => {
      this.timer = null;
      this.pending = null;
      void this.ports.apply(value, keyboard)
        .catch(error => { if (sequence === this.sequence) this.ports.failed(error); })
        .finally(() => {
          if (sequence !== this.sequence) return;
          this.keyboard = false;
          this.ports.settled(clearKeyboard);
        });
    };
    if (delay <= 0) run();
    else this.timer = setTimeout(run, delay);
  }

  flush(): void {
    const target = this.pending ?? this.draft;
    if (target) this.commit(target.value, 0, target.keyboard);
  }

  cancel(): void {
    this.clearTimer();
    this.sequence++;
    this.draft = this.pending = null;
    this.keyboard = false;
    this.ports.settled(true);
  }

  private clearTimer(): void {
    if (this.timer !== null) clearTimeout(this.timer);
    this.timer = null;
  }
}
