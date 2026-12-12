import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetUnauthorized, UNAUTHORIZED_EVENT, type UnauthorizedDetail } from "../lib/authEvents";
import { apiGet, apiPost, isUnauthorizedError } from "./client";

const fetchMock = vi.fn();

function jsonResponse(body: unknown, status = 200, statusText = "OK"): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText,
    json: async () => body,
  } as Response;
}

describe("apiRequest", () => {
  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal("fetch", fetchMock);
    resetUnauthorized();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("sends API requests with credentials and a JSON content type", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ value: 42 }));

    await expect(apiGet<{ value: number }>("/thing")).resolves.toEqual({ value: 42 });

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/thing",
      expect.objectContaining({ method: "GET", credentials: "include" }),
    );
    const init = fetchMock.mock.calls[0][1] as RequestInit;
    expect(new Headers(init.headers).get("Content-Type")).toBe("application/json");
  });

  it("forwards caller aborts to the request signal", async () => {
    const caller = new AbortController();
    let internalSignal: AbortSignal | undefined;
    fetchMock.mockImplementation((_url: string, init: RequestInit) => {
      internalSignal = init.signal ?? undefined;
      return new Promise((_resolve, reject) => {
        internalSignal?.addEventListener(
          "abort",
          () => reject(internalSignal?.reason ?? new DOMException("Aborted", "AbortError")),
          { once: true },
        );
      });
    });

    const reason = new Error("cancelled");
    const request = apiGet("/thing", { signal: caller.signal });
    caller.abort(reason);

    await expect(request).rejects.toBe(reason);
    expect(internalSignal).toBeInstanceOf(AbortSignal);
    expect(internalSignal).not.toBe(caller.signal);
    expect(internalSignal?.aborted).toBe(true);
  });

  it("clears its timeout timer after a completed request", async () => {
    vi.useFakeTimers();
    try {
      fetchMock.mockResolvedValue(jsonResponse({ ok: true }));

      await apiGet("/thing");

      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it("reports a timeout instead of an unknown error", async () => {
    vi.useFakeTimers();
    try {
      fetchMock.mockImplementation((_url: string, init: RequestInit) => {
        return new Promise((_resolve, reject) => {
          init.signal?.addEventListener(
            "abort",
            () => reject(new DOMException("The operation was aborted.", "AbortError")),
            { once: true },
          );
        });
      });

      const request = apiGet("/slow", { timeout: 1000 });
      const assertion = expect(request).rejects.toThrow("Request timed out after 1s");
      await vi.advanceTimersByTimeAsync(1000);
      await assertion;
    } finally {
      vi.useRealTimers();
    }
  });

  it("exposes the HTTP status on failures", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ detail: "nope" }, 409, "Conflict"));

    const error = await apiGet("/thing").catch((e: unknown) => e);

    expect(error).toBeInstanceOf(Error);
    expect((error as { name: string }).name).toBe("ApiError");
    expect((error as { status: number }).status).toBe(409);
    expect((error as Error).message).toBe("nope");
  });

  it("formats FastAPI validation issues into a readable message", async () => {
    fetchMock.mockResolvedValue(
      jsonResponse(
        { detail: [{ loc: ["body", "count"], msg: "Input should be at least 1" }] },
        422,
        "Unprocessable Entity",
      ),
    );

    await expect(apiGet("/thing")).rejects.toThrow("count: Input should be at least 1");
  });

  it("echoes the CSRF cookie on mutating requests only", async () => {
    // biome-ignore lint/suspicious/noDocumentCookie: test sets the CSRF cookie the client reads
    document.cookie = "ampy3_csrf=token-123";
    fetchMock.mockResolvedValue(jsonResponse({ ok: true }));

    await apiGet("/read");
    const readInit = fetchMock.mock.calls[0][1] as RequestInit;
    expect(new Headers(readInit.headers).get("X-CSRF-Token")).toBeNull();

    await apiPost("/write", { value: 1 });
    const writeInit = fetchMock.mock.calls[1][1] as RequestInit;
    expect(new Headers(writeInit.headers).get("X-CSRF-Token")).toBe("token-123");

    // biome-ignore lint/suspicious/noDocumentCookie: test clears the cookie set above
    document.cookie = "ampy3_csrf=; expires=Thu, 01 Jan 1970 00:00:00 GMT";
  });

  it("does not emit unauthorized when suppressed, and still surfaces a 401 ApiError", async () => {
    const events: UnauthorizedDetail[] = [];
    const listener = (event: Event) =>
      events.push((event as CustomEvent<UnauthorizedDetail>).detail);
    window.addEventListener(UNAUTHORIZED_EVENT, listener);
    fetchMock.mockResolvedValue(jsonResponse({}, 401, "Unauthorized"));

    try {
      const error = await apiGet("/probe", { suppressUnauthorized: true }).catch((e: unknown) => e);

      expect(events).toEqual([]);
      expect(isUnauthorizedError(error)).toBe(true);
      expect((error as { status: number }).status).toBe(401);
    } finally {
      window.removeEventListener(UNAUTHORIZED_EVENT, listener);
    }
  });

  it("signals unauthorized responses only once", async () => {
    const events: UnauthorizedDetail[] = [];
    const listener = (event: Event) =>
      events.push((event as CustomEvent<UnauthorizedDetail>).detail);
    window.addEventListener(UNAUTHORIZED_EVENT, listener);
    fetchMock.mockResolvedValue(jsonResponse({}, 401, "Unauthorized"));

    try {
      await expect(apiGet("/one")).rejects.toThrow("unauthenticated");
      await expect(apiGet("/two")).rejects.toThrow("unauthenticated");

      expect(events).toEqual([{ from: "/" }]);
    } finally {
      window.removeEventListener(UNAUTHORIZED_EVENT, listener);
    }
  });
});
