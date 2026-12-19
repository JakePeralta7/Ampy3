import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetUnauthorized, UNAUTHORIZED_EVENT, type UnauthorizedDetail } from "../lib/authEvents";
import envelopesTable from "../test/error-envelopes.contract.json";
import { ApiError, apiGet, apiPost, fieldErrorsOf, isUnauthorizedError } from "./client";

interface ContractEnvelope {
  type: string;
  title: string;
  status: number;
  detail: string;
  instance?: string;
  code: string;
  request_id?: string;
  errors?: { field: string; code: string; detail: string }[];
  fields?: Record<string, string>;
}

const envelopes: Record<string, ContractEnvelope> = envelopesTable;

const fetchMock = vi.fn();

function jsonResponse(body: unknown, status = 200, statusText = "OK"): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText,
    url: "",
    headers: new Headers(),
    text: async () => (body === undefined ? "" : JSON.stringify(body)),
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

  it("resolves 204 responses to undefined", async () => {
    fetchMock.mockResolvedValue(jsonResponse(undefined, 204, "No Content"));

    await expect(apiGet("/thing")).resolves.toBeUndefined();
  });

  it("surfaces network failures as the shared ApiError with status 0", async () => {
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));

    const error = await apiGet("/thing").catch((e: unknown) => e);

    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(0);
    expect((error as ApiError).code).toBe("network_error");
    expect((error as Error).message).toBe("Failed to fetch");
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

  it("exposes field-keyed validation issues on ApiError without secret input", async () => {
    fetchMock.mockResolvedValue(
      jsonResponse(
        {
          detail: [
            {
              loc: ["body", "oidc_issuer_url"],
              msg: "Value error, OIDC Issuer URL must be an absolute http(s) URL",
            },
            { loc: ["body", "oidc_client_id"], msg: "String should have at most 512 characters" },
          ],
        },
        422,
        "Unprocessable Entity",
      ),
    );

    const error = await apiGet("/thing").catch((e: unknown) => e);

    expect((error as { status: number }).status).toBe(422);
    expect((error as Error).message).toBe(
      "oidc_issuer_url: OIDC Issuer URL must be an absolute http(s) URL; oidc_client_id: String should have at most 512 characters",
    );
    expect(fieldErrorsOf(error as ApiError)).toEqual({
      oidc_issuer_url: "OIDC Issuer URL must be an absolute http(s) URL",
      oidc_client_id: "String should have at most 512 characters",
    });
  });

  it("exposes field errors from the integration service's string-keyed 422 envelope", async () => {
    fetchMock.mockResolvedValue(
      jsonResponse(
        {
          detail: "Invalid integration configuration: base_url: Enter a valid URL",
          errors: {
            base_url: "Enter a valid URL",
            token: "Required to enable the connection",
          },
        },
        422,
        "Unprocessable Entity",
      ),
    );

    const error = await apiGet("/thing").catch((e: unknown) => e);

    expect((error as { status: number }).status).toBe(422);
    expect((error as Error).message).toBe(
      "Invalid integration configuration: base_url: Enter a valid URL",
    );
    expect(fieldErrorsOf(error as ApiError)).toEqual({
      base_url: "Enter a valid URL",
      token: "Required to enable the connection",
    });
  });

  it("parses the canonical problem envelope and exposes code, title and request id", async () => {
    fetchMock.mockResolvedValue(
      jsonResponse(
        {
          type: "about:blank",
          title: "Unprocessable Entity",
          status: 422,
          detail: "Request validation failed",
          instance: "/api/v1/thing",
          code: "validation_error",
          request_id: "req-42",
          errors: [
            { field: "count", code: "greater_than_equal", detail: "Input should be at least 1" },
            { field: "name", code: "missing", detail: "Field required" },
          ],
        },
        422,
        "Unprocessable Entity",
      ),
    );

    const error = await apiGet("/thing").catch((e: unknown) => e);

    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(422);
    expect((error as ApiError).code).toBe("validation_error");
    expect((error as ApiError).title).toBe("Unprocessable Entity");
    expect((error as ApiError).requestId).toBe("req-42");
    expect((error as Error).message).toBe("Request validation failed");
    expect(fieldErrorsOf(error as ApiError)).toEqual({
      count: "Input should be at least 1",
      name: "Field required",
    });
    expect((error as ApiError).fields).toEqual({
      count: ["Input should be at least 1"],
      name: ["Field required"],
    });
  });

  it("formats canonical field errors when no detail string is present", async () => {
    fetchMock.mockResolvedValue(
      jsonResponse(
        {
          code: "validation_error",
          errors: [{ field: "base_url", code: "invalid", detail: "Enter a valid URL" }],
        },
        422,
        "Unprocessable Entity",
      ),
    );

    const error = await apiGet("/thing").catch((e: unknown) => e);

    expect((error as Error).message).toBe("base_url: Enter a valid URL");
    expect(fieldErrorsOf(error as ApiError)).toEqual({ base_url: "Enter a valid URL" });
  });

  it("accepts the legacy message shape", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ message: "legacy boom" }, 400, "Bad Request"));

    await expect(apiGet("/thing")).rejects.toThrow("legacy boom");
  });

  it("accepts a legacy fields map without dropping it", async () => {
    fetchMock.mockResolvedValue(
      jsonResponse(
        { detail: "invalid", fields: { token: "Required" } },
        422,
        "Unprocessable Entity",
      ),
    );

    const error = await apiGet("/thing").catch((e: unknown) => e);

    expect(fieldErrorsOf(error as ApiError)).toEqual({ token: "Required" });
  });

  it("keeps a bare detail string as the message", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ detail: "nope" }, 404, "Not Found"));

    await expect(apiGet("/thing")).rejects.toThrow("nope");
  });

  it("parses the canonical 401 envelope while still signalling unauthorized", async () => {
    const events: UnauthorizedDetail[] = [];
    const listener = (event: Event) =>
      events.push((event as CustomEvent<UnauthorizedDetail>).detail);
    window.addEventListener(UNAUTHORIZED_EVENT, listener);
    fetchMock.mockResolvedValue(
      jsonResponse(
        {
          type: "about:blank",
          title: "Unauthorized",
          status: 401,
          detail: "Session expired",
          instance: "/api/v1/syncs/",
          code: "unauthorized",
          request_id: "req-401",
        },
        401,
        "Unauthorized",
      ),
    );

    try {
      const error = await apiGet("/thing").catch((e: unknown) => e);

      expect((error as ApiError).status).toBe(401);
      expect((error as Error).message).toBe("Session expired");
      expect((error as ApiError).code).toBe("unauthorized");
      expect((error as ApiError).requestId).toBe("req-401");
      expect((error as ApiError).title).toBe("Unauthorized");
      expect(events).toEqual([{ from: "/" }]);
    } finally {
      window.removeEventListener(UNAUTHORIZED_EVENT, listener);
    }
  });

  it("keeps the middleware's not_configured 401 code and detail", async () => {
    fetchMock.mockResolvedValue(
      jsonResponse(
        {
          type: "about:blank",
          title: "Unauthorized",
          status: 401,
          detail: "not configured",
          instance: "/api/v1/settings/",
          code: "not_configured",
        },
        401,
        "Unauthorized",
      ),
    );

    const error = await apiGet("/settings").catch((e: unknown) => e);

    expect((error as Error).message).toBe("not configured");
    expect((error as ApiError).code).toBe("not_configured");
  });

  it("falls back to the unauthenticated message for an empty 401 body", async () => {
    fetchMock.mockResolvedValue(jsonResponse({}, 401, "Unauthorized"));

    await expect(apiGet("/thing")).rejects.toThrow("unauthenticated");
  });

  it("retries once on a canonical csrf_error 403", async () => {
    // biome-ignore lint/suspicious/noDocumentCookie: test sets the stale CSRF cookie the client reads
    document.cookie = "ampy3_csrf=stale-token";
    fetchMock
      .mockImplementationOnce(async () => {
        // biome-ignore lint/suspicious/noDocumentCookie: test simulates the server minting a fresh token on the 403 response
        document.cookie = "ampy3_csrf=fresh-token";
        return jsonResponse(
          {
            type: "about:blank",
            title: "Forbidden",
            status: 403,
            detail: "Request blocked",
            code: "csrf_error",
          },
          403,
          "Forbidden",
        );
      })
      .mockResolvedValueOnce(jsonResponse({ updated: true }));

    await expect(apiPost("/write", { value: 1 })).resolves.toEqual({ updated: true });

    expect(fetchMock).toHaveBeenCalledTimes(2);
    const retryInit = fetchMock.mock.calls[1][1] as RequestInit;
    expect(new Headers(retryInit.headers).get("X-CSRF-Token")).toBe("fresh-token");

    // biome-ignore lint/suspicious/noDocumentCookie: test clears the cookie set above
    document.cookie = "ampy3_csrf=; expires=Thu, 01 Jan 1970 00:00:00 GMT";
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

  it("retries exactly once on a CSRF 403, carrying the freshly minted token", async () => {
    // biome-ignore lint/suspicious/noDocumentCookie: test sets the stale CSRF cookie the client reads
    document.cookie = "ampy3_csrf=stale-token";
    fetchMock
      .mockImplementationOnce(async () => {
        // biome-ignore lint/suspicious/noDocumentCookie: test simulates the server minting a fresh token on the 403 response
        document.cookie = "ampy3_csrf=fresh-token";
        return jsonResponse({ detail: "CSRF token missing or invalid" }, 403, "Forbidden");
      })
      .mockResolvedValueOnce(jsonResponse({ updated: true }));

    await expect(apiPost("/write", { value: 1 })).resolves.toEqual({ updated: true });

    expect(fetchMock).toHaveBeenCalledTimes(2);
    const firstInit = fetchMock.mock.calls[0][1] as RequestInit;
    expect(new Headers(firstInit.headers).get("X-CSRF-Token")).toBe("stale-token");
    const retryInit = fetchMock.mock.calls[1][1] as RequestInit;
    expect(new Headers(retryInit.headers).get("X-CSRF-Token")).toBe("fresh-token");

    // biome-ignore lint/suspicious/noDocumentCookie: test clears the cookie set above
    document.cookie = "ampy3_csrf=; expires=Thu, 01 Jan 1970 00:00:00 GMT";
  });

  it("surfaces a second CSRF 403 as an error after exactly one retry", async () => {
    // biome-ignore lint/suspicious/noDocumentCookie: test sets the stale CSRF cookie the client reads
    document.cookie = "ampy3_csrf=stale-token";
    fetchMock
      .mockImplementationOnce(async () => {
        // biome-ignore lint/suspicious/noDocumentCookie: test simulates the server minting a fresh token on the 403 response
        document.cookie = "ampy3_csrf=fresh-token";
        return jsonResponse({ detail: "CSRF token missing or invalid" }, 403, "Forbidden");
      })
      .mockResolvedValueOnce(
        jsonResponse({ detail: "CSRF token missing or invalid" }, 403, "Forbidden"),
      );

    const error = await apiPost("/write", { value: 1 }).catch((e: unknown) => e);

    expect(fetchMock).toHaveBeenCalledTimes(2);
    const retryInit = fetchMock.mock.calls[1][1] as RequestInit;
    expect(new Headers(retryInit.headers).get("X-CSRF-Token")).toBe("fresh-token");
    expect((error as { status: number }).status).toBe(403);
    expect((error as Error).message).toBe("CSRF token missing or invalid");

    // biome-ignore lint/suspicious/noDocumentCookie: test clears the cookie set above
    document.cookie = "ampy3_csrf=; expires=Thu, 01 Jan 1970 00:00:00 GMT";
  });

  it("does not retry a genuine authorization 403", async () => {
    // biome-ignore lint/suspicious/noDocumentCookie: test sets the CSRF cookie the client reads
    document.cookie = "ampy3_csrf=token-123";
    fetchMock.mockResolvedValue(
      jsonResponse({ detail: "You do not have permission to edit this rule" }, 403, "Forbidden"),
    );

    const error = await apiPost("/write", { value: 1 }).catch((e: unknown) => e);

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect((error as { status: number }).status).toBe(403);
    expect((error as Error).message).toBe("You do not have permission to edit this rule");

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
  it("normalizes legacy FastAPI detail issue arrays through the shared parser", async () => {
    fetchMock.mockResolvedValue(
      jsonResponse(
        {
          detail: [
            { loc: ["body", "name"], msg: "Field required", type: "missing" },
            { loc: ["query", "limit"], msg: "Value error, must be positive", type: "value_error" },
            "plain issue",
          ],
        },
        422,
        "Unprocessable Entity",
      ),
    );

    const error = (await apiGet("/thing").catch((e: unknown) => e)) as ApiError;

    expect(error.message).toBe("name: Field required; limit: must be positive; plain issue");
    expect(error.errors).toEqual([
      { field: "name", code: "missing", detail: "Field required" },
      { field: "limit", code: "value_error", detail: "must be positive" },
    ]);
    expect(fieldErrorsOf(error)).toEqual({
      name: "Field required",
      limit: "must be positive",
    });
  });

  it.each(Object.entries(envelopes))(
    "routes the %s contract envelope through the shared parser and app policy",
    async (status, body) => {
      const events: UnauthorizedDetail[] = [];
      const listener = (event: Event) =>
        events.push((event as CustomEvent<UnauthorizedDetail>).detail);
      window.addEventListener(UNAUTHORIZED_EVENT, listener);
      fetchMock.mockResolvedValue(jsonResponse(body, Number(status), body.title));

      try {
        const error = (await apiGet("/contract").catch((e: unknown) => e)) as ApiError;

        expect(error).toBeInstanceOf(ApiError);
        expect(error.status).toBe(Number(status));
        expect(error.message).toBe(body.detail);
        expect(error.title).toBe(body.title);
        expect(error.code).toBe(body.code);
        expect(error.requestId).toBe(body.request_id);
        expect(error.body).toEqual(body);
        for (const [field, detail] of Object.entries(body.fields ?? {})) {
          expect(fieldErrorsOf(error)[field]).toContain(detail);
        }
        expect(events).toEqual(Number(status) === 401 ? [{ from: "/" }] : []);
      } finally {
        window.removeEventListener(UNAUTHORIZED_EVENT, listener);
      }
    },
  );
  it("keeps the HTTP status fallback for empty error bodies", async () => {
    fetchMock.mockResolvedValue(jsonResponse(undefined, 409, "Conflict"));

    await expect(apiGet("/thing")).rejects.toThrow("HTTP 409: Conflict");
  });

  it("keeps the HTTP status fallback for non-JSON error bodies", async () => {
    fetchMock.mockResolvedValue({
      ok: false,
      status: 502,
      statusText: "Bad Gateway",
      url: "",
      headers: new Headers(),
      text: async () => "upstream unavailable",
    } as Response);

    await expect(apiGet("/thing")).rejects.toThrow("HTTP 502: Bad Gateway");
  });
});
