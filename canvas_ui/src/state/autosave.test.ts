import { afterEach, describe, expect, it, vi } from 'vitest';

import { createAutosaver } from './autosave';

describe('createAutosaver', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it('saves only the latest scheduled document after 500ms', async () => {
    vi.useFakeTimers();
    const save = vi.fn(async (value: string) => value.toUpperCase());
    const autosaver = createAutosaver(save, 500);
    autosaver.schedule('first');
    autosaver.schedule('latest');
    await vi.advanceTimersByTimeAsync(499);
    expect(save).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    expect(save).toHaveBeenCalledOnce();
    expect(save).toHaveBeenCalledWith('latest');
  });

  it('flushes immediately and cancel prevents a pending save', async () => {
    vi.useFakeTimers();
    const save = vi.fn(async (value: string) => value);
    const autosaver = createAutosaver(save, 500);
    autosaver.schedule('flush');
    await expect(autosaver.flush()).resolves.toBe('flush');
    expect(save).toHaveBeenCalledOnce();
    autosaver.schedule('cancelled');
    autosaver.cancel();
    await vi.advanceTimersByTimeAsync(500);
    expect(save).toHaveBeenCalledOnce();
  });
});
