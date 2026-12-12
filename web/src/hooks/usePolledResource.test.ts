import { act, renderHook } from "@testing-library/react";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { usePolledResource } from "./usePolledResource";

vi.mock("sonner", () => ({ toast: { error: vi.fn() } }));

const errorToast = vi.mocked(toast.error);

async function flush() {
  await act(async () => {
    await Promise.resolve();
  });
}

describe("usePolledResource", () => {
  beforeEach(() => {
    errorToast.mockClear();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("reports a failure once per outage, and again after a recovery", async () => {
    let failing = true;
    const load = vi.fn(async () => {
      if (failing) throw new Error("backend down");
      return { ok: true };
    });

    const { result } = renderHook(() =>
      usePolledResource(load, { errorMessage: "Failed to load", intervalMs: 60_000 }),
    );
    await flush(); // initial poll fails

    await act(async () => {
      await result.current.refresh();
      await result.current.refresh();
    });

    // Three failed polls, one toast.
    expect(load).toHaveBeenCalledTimes(3);
    expect(errorToast).toHaveBeenCalledTimes(1);

    failing = false;
    await act(async () => {
      await result.current.refresh();
    });
    expect(result.current.error).toBeNull();

    failing = true;
    await act(async () => {
      await result.current.refresh();
    });
    // A new outage is worth reporting again.
    expect(errorToast).toHaveBeenCalledTimes(2);
  });

  it("dedupes concurrent refreshes into a single in-flight load", async () => {
    let release: (value: { ok: boolean }) => void = () => {};
    const gate = new Promise<{ ok: boolean }>((resolve) => {
      release = resolve;
    });
    const load = vi.fn(() => gate);

    const { result } = renderHook(() =>
      usePolledResource(load, { errorMessage: "Failed to load", intervalMs: 60_000 }),
    );

    // The mount poll is in flight; extra refreshes join it instead of
    // issuing parallel loads.
    const first = result.current.refresh();
    const second = result.current.refresh();
    release({ ok: true });

    await act(async () => {
      await Promise.all([first, second]);
    });
    await flush();

    expect(load).toHaveBeenCalledTimes(1);
    expect(result.current.data).toEqual({ ok: true });
  });

  it("does not toast when notifyOnError is false but still exposes the error", async () => {
    const load = vi.fn(async () => {
      throw new Error("backend down");
    });

    const { result } = renderHook(() =>
      usePolledResource(load, {
        errorMessage: "Failed to load",
        intervalMs: 60_000,
        notifyOnError: false,
      }),
    );
    await flush();

    expect(result.current.error).toBe("backend down");
    expect(errorToast).not.toHaveBeenCalled();
  });

  it("exposes the loaded data and clears the error", async () => {
    const { result } = renderHook(() =>
      usePolledResource(async () => 42, { errorMessage: "nope", intervalMs: 60_000 }),
    );
    await flush();

    expect(result.current.data).toBe(42);
    expect(result.current.loading).toBe(false);
    expect(result.current.lastUpdated).toBeInstanceOf(Date);
  });
});
