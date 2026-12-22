import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { useHashTarget } from "./useHashTarget";

afterEach(() => {
  window.history.replaceState(null, "", "/");
});

describe("useHashTarget", () => {
  it("tracks the hash without '#' and scrolls the matching element into view", async () => {
    const target = document.createElement("div");
    target.id = "timeouts-sessions";
    const scrollIntoView = vi.fn();
    target.scrollIntoView = scrollIntoView;
    document.body.append(target);
    window.history.replaceState(null, "", "#timeouts-sessions");

    const { result } = renderHook(() => useHashTarget());

    expect(result.current).toBe("timeouts-sessions");
    await waitFor(() => expect(scrollIntoView).toHaveBeenCalledWith({ block: "start" }));

    act(() => {
      window.history.replaceState(null, "", "#retention");
      window.dispatchEvent(new HashChangeEvent("hashchange"));
    });

    await waitFor(() => expect(result.current).toBe("retention"));
    target.remove();
  });

  it("returns null for an empty hash", () => {
    const { result } = renderHook(() => useHashTarget());
    expect(result.current).toBeNull();
  });
});
