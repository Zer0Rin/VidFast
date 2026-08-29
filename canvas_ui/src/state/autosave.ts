export interface Autosaver<TValue, TResult> {
  schedule(value: TValue): void;
  flush(): Promise<TResult | undefined>;
  cancel(): void;
}

export function createAutosaver<TValue, TResult>(
  save: (value: TValue) => Promise<TResult>,
  delay = 500,
): Autosaver<TValue, TResult> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  let pending: TValue | undefined;
  let running: Promise<TResult | undefined> | undefined;

  function clearTimer() {
    if (timer !== undefined) {
      clearTimeout(timer);
      timer = undefined;
    }
  }

  async function flush(): Promise<TResult | undefined> {
    clearTimer();
    if (running !== undefined) {
      await running;
    }
    if (pending === undefined) {
      return undefined;
    }
    const value = pending;
    pending = undefined;
    running = save(value);
    try {
      return await running;
    } finally {
      running = undefined;
      if (pending !== undefined && timer === undefined) {
        timer = setTimeout(() => {
          void flush().catch(() => undefined);
        }, delay);
      }
    }
  }

  return {
    schedule(value) {
      pending = value;
      clearTimer();
      timer = setTimeout(() => {
        void flush().catch(() => undefined);
      }, delay);
    },
    flush,
    cancel() {
      clearTimer();
      pending = undefined;
    },
  };
}
