import { installVitePreloadErrorHandler } from "@ui/lib/preloadError";
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

// Ampy3 consumes the shared preload-recovery helper; this test pins the app's
// storage key and the anti-loop guard semantics to that configuration.
const STORAGE_KEY = "ampy3:vite-preload-error-reload-at";

describe("vite:preloadError handler (shared helper, Ampy3 key)", () => {
  const reload = vi.fn(() => undefined);
  let now = 1_000_000;
  let uninstall: (() => void) | undefined;

  beforeAll(() => {
    uninstall = installVitePreloadErrorHandler({
      storageKey: STORAGE_KEY,
      now: () => now,
      reload,
      storage: window.sessionStorage,
    });
    // Installing again must be a no-op (registered once at app entry).
    installVitePreloadErrorHandler({ storageKey: STORAGE_KEY, reload });
  });

  beforeEach(() => {
    reload.mockClear();
    now = 1_000_000;
    window.sessionStorage.clear();
  });

  afterAll(() => {
    uninstall?.();
  });

  function dispatchPreloadError(): void {
    window.dispatchEvent(new Event("vite:preloadError"));
  }

  it("reloads the page once on a preload error", () => {
    dispatchPreloadError();

    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("does not reload again inside the guard window", () => {
    dispatchPreloadError();
    dispatchPreloadError();
    dispatchPreloadError();

    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("reloads again once the guard window has expired", () => {
    dispatchPreloadError();
    now += 10_001;
    dispatchPreloadError();

    expect(reload).toHaveBeenCalledTimes(2);
  });

  it("ignores non-preload errors", () => {
    window.dispatchEvent(new Event("error"));
    window.dispatchEvent(new Event("unhandledrejection"));

    expect(reload).not.toHaveBeenCalled();
  });
});
