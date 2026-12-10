export interface SaveCoordinatorOptions<T> {
  initialValue: T;
  saveFn: (value: T) => Promise<T>;
  onServerApplied: (serverValue: T) => void;
  onError?: (err: unknown) => void;
  onSavingChange?: (saving: boolean) => void;
}

export interface MarkLocalChangeOptions {
  immediate?: boolean;
  debounceMs?: number;
}

export interface FlushOptions {
  rethrow?: boolean;
}

interface SaveStepOutcome {
  ok: boolean;
  savedVersion: number;
  error?: unknown;
}

/**
 * Monotonic-version, single-flight save coordinator for debounced & immediate
 * persistence (`PUT /api/queue`, `PUT /api/policy`).
 */
export class SaveCoordinator<T> {
  private version = 0;
  private dirty = false;
  private latestValue: T;
  private timerId: ReturnType<typeof setTimeout> | null = null;
  private inFlightPromise: Promise<SaveStepOutcome> | null = null;
  private disposed = false;

  private readonly saveFn: (value: T) => Promise<T>;
  private readonly onServerApplied: (serverValue: T) => void;
  private readonly onError?: (err: unknown) => void;
  private readonly onSavingChange?: (saving: boolean) => void;

  constructor(options: SaveCoordinatorOptions<T>) {
    this.latestValue = options.initialValue;
    this.saveFn = options.saveFn;
    this.onServerApplied = options.onServerApplied;
    this.onError = options.onError;
    this.onSavingChange = options.onSavingChange;
  }

  getValue(): T {
    return this.latestValue;
  }

  getVersion(): number {
    return this.version;
  }

  isDirty(): boolean {
    return this.dirty;
  }

  isSaving(): boolean {
    return this.inFlightPromise !== null;
  }

  private clearTimer(): void {
    if (this.timerId !== null) {
      clearTimeout(this.timerId);
      this.timerId = null;
    }
  }

  markLocalChange(value: T, options?: MarkLocalChangeOptions): void {
    if (this.disposed) return;
    this.version += 1;
    this.latestValue = value;
    this.dirty = true;
    this.clearTimer();

    if (options?.immediate) {
      void this.flush({ rethrow: false });
      return;
    }

    const delay = options?.debounceMs ?? 500;
    this.timerId = setTimeout(() => {
      this.timerId = null;
      void this.flush({ rethrow: false });
    }, delay);
  }

  applyServerState(value: T): void {
    this.clearTimer();
    this.version += 1;
    this.latestValue = value;
    this.dirty = false;
  }

  async cancelPendingAndWait(): Promise<void> {
    this.clearTimer();
    this.version += 1;
    this.dirty = false;
    while (this.inFlightPromise !== null) {
      await this.inFlightPromise;
    }
  }

  async flush(options?: FlushOptions): Promise<void> {
    this.clearTimer();
    const rethrow = options?.rethrow === true;

    let lastFailure: { version: number; error: unknown } | null = null;

    if (this.inFlightPromise !== null) {
      const outcome = await this.inFlightPromise;
      if (!outcome.ok) {
        lastFailure = { version: outcome.savedVersion, error: outcome.error };
      }
    }

    while (this.dirty && !this.disposed) {
      if (lastFailure !== null && lastFailure.version === this.version) {
        break;
      }

      if (this.inFlightPromise !== null) {
        const outcome = await this.inFlightPromise;
        if (!outcome.ok) {
          lastFailure = { version: outcome.savedVersion, error: outcome.error };
        }
        continue;
      }

      const outcome = await this.startSingleFlightSave();
      if (!outcome.ok) {
        lastFailure = { version: outcome.savedVersion, error: outcome.error };
        if (this.version === outcome.savedVersion) {
          break;
        }
      } else {
        lastFailure = null;
      }
    }

    if (rethrow && lastFailure !== null && this.dirty) {
      throw lastFailure.error;
    }
  }

  private startSingleFlightSave(): Promise<SaveStepOutcome> {
    const savedVersion = this.version;
    const payload = this.latestValue;
    this.dirty = false;
    this.onSavingChange?.(true);

    let run: Promise<SaveStepOutcome> | null = null;
    run = (async (): Promise<SaveStepOutcome> => {
      try {
        const serverValue = await this.saveFn(payload);
        if (!this.disposed && this.version === savedVersion) {
          this.latestValue = serverValue;
          this.onServerApplied(serverValue);
        }
        return { ok: true, savedVersion };
      } catch (error) {
        if (!this.disposed && this.version === savedVersion) {
          this.dirty = true;
        }
        if (!this.disposed) {
          this.onError?.(error);
        }
        return { ok: false, savedVersion, error };
      } finally {
        if (this.inFlightPromise === run) {
          this.inFlightPromise = null;
        }
        if (!this.disposed) {
          this.onSavingChange?.(false);
        }
      }
    })();

    this.inFlightPromise = run;
    return run;
  }

  activate(): void {
    this.disposed = false;
  }

  dispose(): void {
    this.disposed = true;
    this.clearTimer();
  }
}

export function resolveTtsExpanded(
  expandedMap: Readonly<Record<string, boolean>>,
  itemId: string,
  ttsText: string | null | undefined,
): boolean {
  return expandedMap[itemId] ?? Boolean(ttsText);
}
