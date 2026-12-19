/**
 * Unified HTTP client for API communication.
 *
 * Transport, timeout and cancellation come from the shared
 * `fetchJson` (@jakeperalta7/ui-components/lib/http); this module keeps the
 * Ampy3 policy on top of it: the `/api` base URL, JSON headers, the CSRF
 * double-submit header and one-shot retry, 401 signalling, and the app's
 * FastAPI/legacy normalization and message policy. All API calls go through this
 * client or services built on it.
 */

import {
  ApiError,
  type ApiFieldError,
  fetchJson,
  NON_FIELD_ERROR_FIELD,
  parseApiErrorBody,
  TimeoutError,
} from "@ui/lib/http";

import { emitUnauthorized } from "../lib/authEvents";

/** The shared HTTP error class: one ApiError across the app. */
export { ApiError } from "@ui/lib/http";

const API_BASE_URL = "/api";

export interface FetchOptions extends RequestInit {
  timeout?: number;
  /**
   * When true, a 401 response does not emit the global unauthorized event.
   * Used by probes that run before/without a session (the initial
   * ``/auth/me`` check, the setup-state probe) where ProtectedRoute — not a
   * hijacking redirect to /login — owns the unauthenticated case.
   */
  suppressUnauthorized?: boolean;
}

interface FastApiIssue {
  loc?: unknown;
  msg?: unknown;
  type?: unknown;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Field path for a FastAPI issue: `loc` without its request-source prefix. */
function issueField(loc: unknown): string {
  if (!Array.isArray(loc)) return "";
  return loc.filter((part) => part !== "body" && part !== "query" && part !== "path").join(".");
}

function issueMessage(issue: FastApiIssue): string {
  const message = typeof issue.msg === "string" && issue.msg ? issue.msg : "Invalid value";
  return message.replace(/^Value error,\s*/, "");
}

/**
 * Reshape FastAPI's legacy validation body (`detail` as `[{loc, msg, type}]`)
 * into the canonical envelope the shared parser understands.
 *
 * `parseApiErrorBody` reads canonical `errors` entries and a string `detail`;
 * this adapter translates only that one legacy field. Issues become canonical
 * field errors (in the app's historical order: `detail` issues, then canonical
 * `errors`, then `fields`) plus a readable detail string. Every other body
 * shape passes through untouched.
 */
function normalizeFastApiDetail(body: unknown): unknown {
  if (!isRecord(body) || !Array.isArray(body.detail)) return body;

  const messages: string[] = [];
  const issueErrors: ApiFieldError[] = [];
  for (const raw of body.detail) {
    if (typeof raw === "string") {
      if (raw) messages.push(raw);
      continue;
    }
    if (!isRecord(raw)) continue;
    const issue = raw as FastApiIssue;
    const field = issueField(issue.loc);
    const message = issueMessage(issue);
    messages.push(field ? `${field}: ${message}` : message);
    if (field) {
      issueErrors.push({
        field,
        code: typeof issue.type === "string" && issue.type ? issue.type : "invalid",
        detail: message,
      });
    }
  }

  // Reuse the shared parser for any canonical errors/fields the body also
  // carries instead of re-implementing that normalization here.
  const shared = parseApiErrorBody(
    { errors: body.errors, fields: body.fields },
    { status: typeof body.status === "number" ? body.status : 0 },
  );
  const errors = [...issueErrors, ...shared.errors];
  const next: Record<string, unknown> = { ...body, errors };
  const detail = messages.join("; ");
  if (detail) {
    next.detail = detail;
  } else if (errors.length > 0) {
    next.detail = errors.map((entry) => `${entry.field}: ${entry.detail}`).join("; ");
  } else {
    delete next.detail;
  }
  return next;
}

function formatFieldErrors(errors: readonly ApiFieldError[]): string {
  return errors
    .map((entry) =>
      entry.field === NON_FIELD_ERROR_FIELD ? entry.detail : `${entry.field}: ${entry.detail}`,
    )
    .join("; ");
}

/**
 * Ampy3's historical message wording on top of the shared parser.
 *
 * The shared parser prefers a canonical `title`, accepts raw text bodies and
 * falls back to the status text. The UI contract is older: only a
 * detail/message/errors body is shown, 401s without one read
 * "unauthenticated", and empty/non-JSON bodies keep the `HTTP status: text`
 * form. Keep that wording while the parsing itself stays shared.
 */
function ampy3Message(error: ApiError, response: Response, body: unknown): string {
  const record = isRecord(body) ? body : {};
  if (typeof record.detail === "string" && record.detail) return record.detail;
  if (typeof record.message === "string" && record.message) return record.message;
  if (error.errors.length > 0) return formatFieldErrors(error.errors);
  if (record.detail && typeof record.detail === "object") {
    try {
      return JSON.stringify(record.detail);
    } catch {
      // Fall through to the HTTP status.
    }
  }
  if (response.status === 401) return "unauthenticated";
  return `HTTP ${response.status}: ${response.statusText}`;
}

/**
 * Ampy3 policy on top of the shared parser: 401s signal the global
 * unauthorized event (unless suppressed), and the message keeps the app's
 * historical wording (see ampy3Message).
 */
function ampy3ErrorPolicy(error: ApiError, response: Response, body: unknown): ApiError {
  const message = ampy3Message(error, response, body);
  if (message === error.message) return error;

  return new ApiError({
    status: error.status,
    code: error.code,
    message,
    title: error.title,
    detail: error.detail,
    errors: error.errors,
    requestId: error.requestId,
    body: error.body,
    url: error.url,
  });
}

function parseErrorResponse(
  response: Response,
  body: unknown,
  suppressUnauthorized: boolean,
): ApiError {
  if (response.status === 401 && !suppressUnauthorized) {
    emitUnauthorized();
  }
  const normalized = normalizeFastApiDetail(body);
  const error = parseApiErrorBody(normalized, {
    status: response.status,
    statusText: response.statusText,
    url: response.url || undefined,
  });
  return ampy3ErrorPolicy(error, response, normalized);
}

/**
 * Legacy field-error view (`field -> detail`) from a shared ApiError.
 *
 * The shared error stores `fields` as arrays (a field can have several
 * issues); pages render one message per field, so multiple details are
 * joined with `"; "` exactly as the old app-local ApiError merged them.
 */
export function fieldErrorsOf(error: ApiError): Record<string, string> {
  const fieldErrors: Record<string, string> = {};
  for (const [field, details] of Object.entries(error.fields)) {
    fieldErrors[field] = details.join("; ");
  }
  return fieldErrors;
}

const CSRF_COOKIE = "ampy3_csrf";

function readCookie(name: string): string | null {
  const match = document.cookie.match(new RegExp(`(?:^|; )${name}=([^;]*)`));
  return match ? decodeURIComponent(match[1]) : null;
}

/**
 * True when a 403 body indicates the CSRF check rejected the request
 * (the server's detail is "CSRF token missing or invalid", src/main.py),
 * as opposed to a genuine authorization 403, which must not be retried.
 * The server mints a fresh token cookie on the rejected response, so a
 * single retry with the re-read cookie succeeds.
 */
function isCsrfRejection(detail: unknown): boolean {
  return typeof detail === "string" && detail.toLowerCase().includes("csrf");
}

function buildHeaders(headers: HeadersInit | undefined, csrfToken: string | null): Headers {
  const result = new Headers({ "Content-Type": "application/json" });
  if (csrfToken) result.set("X-CSRF-Token", csrfToken);
  // Caller headers win, as they did when they were spread last.
  if (headers) {
    new Headers(headers).forEach((value, key) => {
      result.set(key, value);
    });
  }
  return result;
}

/** True when an error from this client represents a 401 response. */
export function isUnauthorizedError(error: unknown): boolean {
  if (error instanceof ApiError) return error.status === 401;
  return error instanceof Error && error.message === "unauthenticated";
}

/**
 * True for the DOMException browsers throw when an AbortController fires.
 *
 * A DOMException is not an ``instanceof Error`` in every browser, which used to
 * turn every timeout into "Unknown API error occurred".
 */
function isAbortError(error: unknown): boolean {
  if (typeof DOMException !== "undefined" && error instanceof DOMException) {
    return error.name === "AbortError" || error.name === "TimeoutError";
  }
  return error instanceof Error && error.name === "AbortError";
}

/**
 * Creates a fetch request with standard configuration and error handling.
 *
 * @param endpoint - API endpoint path (relative to API base URL)
 * @param options - Fetch options (method, body, headers, timeout, etc.)
 * @returns Parsed response body (`undefined` for 204/empty responses)
 * @throws ApiError on non-2xx responses and network failures
 */
export async function apiRequest<T = unknown>(
  endpoint: string,
  options: FetchOptions = {},
): Promise<T> {
  const { timeout = 30000, suppressUnauthorized = false, ...fetchOptions } = options;
  // Double-submit CSRF: echo the token cookie on state-changing requests.
  const method = (fetchOptions.method ?? "GET").toUpperCase();
  const isMutating = method !== "GET" && method !== "HEAD";
  const url = `${API_BASE_URL}${endpoint}`;
  const init: RequestInit = {
    ...fetchOptions,
    credentials: "include",
    headers: buildHeaders(fetchOptions.headers, isMutating ? readCookie(CSRF_COOKIE) : null),
  };

  try {
    const data = await fetchJson<T>(url, init, {
      timeoutMs: timeout,
      parseError: (response, body) => parseErrorResponse(response, body, suppressUnauthorized),
      // One-shot CSRF retry: the rejected response carries a freshly minted
      // token cookie, so re-reading it recovers from secret rotation /
      // partial cookie clearing. A second 403 is surfaced as the error.
      retry: ({ error, init: retryInit }) => {
        if (!isMutating) return false;
        const body = isRecord(error.body) ? error.body : {};
        if (!isCsrfRejection(body.detail) && error.code !== "csrf_error") return false;
        return {
          ...retryInit,
          headers: buildHeaders(fetchOptions.headers, readCookie(CSRF_COOKIE)),
        };
      },
    });
    return data as T;
  } catch (error) {
    // Keep the app's public error contract for cancellation while the
    // transport (shared fetchJson) owns the abort/timeout composition.
    if (error instanceof TimeoutError) {
      throw new Error(`Request timed out after ${Math.round(timeout / 1000)}s`);
    }
    if (isAbortError(error)) {
      throw new Error("Request cancelled");
    }
    throw error;
  }
}

/**
 * Convenience GET request helper.
 */
export async function apiGet<T = unknown>(endpoint: string, options?: FetchOptions): Promise<T> {
  return apiRequest<T>(endpoint, { ...options, method: "GET" });
}

/**
 * Convenience POST request helper.
 */
export async function apiPost<T = unknown>(
  endpoint: string,
  data?: unknown,
  options?: FetchOptions,
): Promise<T> {
  return apiRequest<T>(endpoint, {
    ...options,
    method: "POST",
    body: data ? JSON.stringify(data) : undefined,
  });
}

/**
 * Convenience PUT request helper.
 */
export async function apiPut<T = unknown>(
  endpoint: string,
  data?: unknown,
  options?: FetchOptions,
): Promise<T> {
  return apiRequest<T>(endpoint, {
    ...options,
    method: "PUT",
    body: data ? JSON.stringify(data) : undefined,
  });
}

/**
 * Convenience DELETE request helper.
 */
export async function apiDelete<T = unknown>(endpoint: string, options?: FetchOptions): Promise<T> {
  return apiRequest<T>(endpoint, { ...options, method: "DELETE" });
}
