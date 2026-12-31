import {
  describeHttpClientContract,
  type HttpConformanceFetchMock,
} from "@ui/test/http-conformance";
import { afterAll, beforeAll, vi } from "vitest";
import { onUnauthorized, resetUnauthorized } from "../lib/authEvents";
import { apiRequest } from "./client";

const CSRF_COOKIE = "ampy3_csrf";

// The shared suite installs its own responses per case and resets this mock
// between cases, so it must start without a default implementation.
const fetchMock = vi.fn() as unknown as HttpConformanceFetchMock;

function setCookieToken(token: string | null): void {
  if (token) {
    // biome-ignore lint/suspicious/noDocumentCookie: test sets the CSRF cookie the client reads
    document.cookie = `${CSRF_COOKIE}=${encodeURIComponent(token)}`;
    return;
  }
  // biome-ignore lint/suspicious/noDocumentCookie: test clears the CSRF cookie between cases
  document.cookie = `${CSRF_COOKIE}=; expires=Thu, 01 Jan 1970 00:00:00 GMT`;
}

beforeAll(() => {
  vi.stubGlobal("fetch", fetchMock);
});

afterAll(() => {
  vi.unstubAllGlobals();
  setCookieToken(null);
  resetUnauthorized();
});

describeHttpClientContract({
  request: (input, init) => {
    // Ampy3 apiRequest prefixes "/api" itself; the shared suite passes full
    // "/api/..." paths, so strip the prefix to avoid "/api/api/...".
    const endpoint = String(input).replace(/^\/api/, "");
    return apiRequest(endpoint, init as RequestInit);
  },
  setCsrfToken: (token) => {
    setCookieToken(token);
  },
  fetchMock,
  timeoutMs: 30_000,
  csrf: { retries: true },
  unauthorized: {
    subscribe: (listener) => onUnauthorized(() => listener()),
    reset: resetUnauthorized,
  },
});
