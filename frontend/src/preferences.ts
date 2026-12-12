export type PreferenceChanges = Record<string, string | null>;
type Save = (changes: PreferenceChanges) => Promise<unknown>;

// Components read synchronously during their first render. Only Lite needs this
// in-memory view of SQLite because its origin can change on every launch.
export class LitePreferences {
  private values: Map<string, string>;
  private pending = new Map<string, string | null>();
  private saving?: Promise<void>;

  constructor(
    initial: Record<string, string>,
    private save: Save,
    private onError: () => void
  ) {
    this.values = new Map(Object.entries(initial));
  }

  getItem(key: string) {
    return this.values.get(key) ?? null;
  }

  setItem(key: string, value: string | null) {
    if (this.getItem(key) === value) return;
    if (value === null) this.values.delete(key);
    else this.values.set(key, value);
    this.pending.set(key, value);
    if (!this.saving) void this.flush().catch(this.onError);
  }

  removeItem(key: string) {
    this.setItem(key, null);
  }

  flush(): Promise<void> {
    if (!this.saving && this.pending.size) {
      this.saving = this.drain();
    }
    return this.saving ?? Promise.resolve();
  }

  private async drain() {
    try {
      while (this.pending.size) {
        const changes = Object.fromEntries(this.pending);
        await this.save(changes);
        for (const [key, value] of Object.entries(changes)) {
          // Keep a newer edit made during the request, even a queue deletion.
          if (this.pending.get(key) === value) this.pending.delete(key);
        }
      }
    } finally {
      this.saving = undefined;
    }
  }
}

let lite: LitePreferences | undefined;

export function initializeLitePreferences(initial: Record<string, string>, save: Save) {
  lite = new LitePreferences(initial, save, () => {
    window.dispatchEvent(new Event("audux:preference-save-failed"));
  });
}

export function flushPreferences() {
  return lite?.flush() ?? Promise.resolve();
}

export const preferenceStorage = {
  getItem(key: string) {
    if (lite) return lite.getItem(key);
    try {
      return window.localStorage.getItem(key);
    } catch {
      return null;
    }
  },
  setItem(key: string, value: string) {
    if (lite) return lite.setItem(key, value);
    try {
      window.localStorage.setItem(key, value);
    } catch {
      // Keep the active preference if browser storage is unavailable.
    }
  },
  removeItem(key: string) {
    if (lite) return lite.removeItem(key);
    try {
      window.localStorage.removeItem(key);
    } catch {
      // Browser storage may be unavailable.
    }
  }
};
