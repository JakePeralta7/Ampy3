import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  emitUnauthorized,
  onUnauthorized,
  RETURN_TO_KEY,
  resetUnauthorized,
  safeReturnPath,
  UNAUTHORIZED_EVENT,
  type UnauthorizedDetail,
} from "../lib/authEvents";

describe("safeReturnPath", () => {
  it("accepts local paths and rejects external or non-path values", () => {
    expect(safeReturnPath("/playlists?tab=all#recent")).toBe("/playlists?tab=all#recent");
    expect(safeReturnPath("//evil.example/steal")).toBeNull();
    expect(safeReturnPath("https://evil.example")).toBeNull();
    expect(safeReturnPath(42)).toBeNull();
    expect(RETURN_TO_KEY).toBe("ampy3:returnTo");
  });
});

describe("emitUnauthorized", () => {
  beforeEach(() => {
    resetUnauthorized();
    window.history.replaceState({}, "", "/playlists?tab=all#recent");
  });

  it("includes the current location once per auth lapse", () => {
    const handler = vi.fn();
    const unsubscribe = onUnauthorized(handler);

    emitUnauthorized();
    emitUnauthorized();

    expect(handler).toHaveBeenCalledTimes(1);
    expect(handler).toHaveBeenCalledWith({ from: "/playlists?tab=all#recent" });
    unsubscribe();
  });

  it("does not emit on the login page", () => {
    window.history.replaceState({}, "", "/login");
    const handler = vi.fn();
    const unsubscribe = onUnauthorized(handler);

    emitUnauthorized();

    expect(handler).not.toHaveBeenCalled();
    unsubscribe();
  });

  it("does not emit on the setup page", () => {
    window.history.replaceState({}, "", "/setup");
    const handler = vi.fn();
    const unsubscribe = onUnauthorized(handler);

    emitUnauthorized();

    expect(handler).not.toHaveBeenCalled();
    unsubscribe();
  });

  it("unsubscribes listeners", () => {
    const handler = vi.fn();
    const unsubscribe = onUnauthorized(handler);
    unsubscribe();

    window.dispatchEvent(
      new CustomEvent<UnauthorizedDetail>(UNAUTHORIZED_EVENT, { detail: { from: "/" } }),
    );

    expect(handler).not.toHaveBeenCalled();
  });
});
