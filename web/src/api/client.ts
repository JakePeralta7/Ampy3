/**
 * Unified HTTP client for API communication.
 *
 * Transport, timeout and cancellation come from the shared
 * `fetchJson` (@jakeperalta7/ui-components/lib/http); this module keeps the
 * Ampy3 policy on top of it: the `/api` base URL, JSON headers, the CSRF
 * double-submit header and one-shot retry, 401 signalling, and the app's
 * FastAPI/legacy error message formatting. All API calls go through this
 * client or services built on it.
 */

import { ApiError, type ApiFieldError, fetchJson, TimeoutError } from "@ui/lib/http";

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

interface ValidationIssue {
  loc?: (string | number)[];
  msg?: string;
  type?: string;
}

/**
 * Error bodies accepted by the client: the canonical problem envelope
 * (`code`, `request_id`, `errors` field entries) plus the legacy shapes
 * (`message`, an `errors` map, a bare `detail` string or FastAPI issue list).
 */
interface ApiErrorBody {
  type?: unknown;
  title?: unknown;
  status?: unknown;
  detail?: unknown;
  instance?: unknown;
  code?: unknown;
  request_id?: unknown;
  errors?: unknown;
  fields?: unknown;
  message?: unknown;
}

function stringValue(value: unknown): string | undefined {
  return typeof value === "string" && value ? value : undefined;
}

function normalizeErrorBody(body: unknown): ApiErrorBody {
  return body !== null && typeof body === "object" ? (body as ApiErrorBody) : {};
}

function formatIssue(issue: ValidationIssue | string): string | null {
  if (typeof issue === "string") return issue || null;
  const location = issue.loc
    ?.filter((part) => part !== "body" && part !== "query" && part !== "path")
    .join(".");
  const message = issue.msg?.replace(/^Value error,\s*/, "") ?? "Invalid value";
  return location ? `${location}: ${message}` : message;
}

function formatErrorEntries(errors: unknown): string[] {
  if (Array.isArray(errors)) {
    return errors
      .map((entry) => {
        if (typeof entry === "string") return entry;
        if (!entry || typeof entry !== "object") return null;
        const record = entry as {
          field?: unknown;
          detail?: unknown;
          message?: unknown;
          msg?: unknown;
          loc?: unknown;
        };
        const detail =
          stringValue(record.detail) ?? stringValue(record.message) ?? stringValue(record.msg);
        const field =
          stringValue(record.field) ??
          (Array.isArray(record.loc) ? record.loc.join(".") : undefined);
        if (detail && field) return `${field}: ${detail}`;
        return detail ?? null;
      })
      .filter((entry): entry is string => Boolean(entry));
  }
  if (errors && typeof errors === "object") {
    return Object.entries(errors as Record<string, unknown>)
      .filter(([, value]) => typeof value === "string" && value)
      .map(([key, value]) => `${key}: ${value as string}`);
  }
  return [];
}

function formatApiError(body: ApiErrorBody, status: number, statusText: string): string {
  const detail = body.detail;
  if (typeof detail === "string" && detail) return detail;
  const message = stringValue(body.message);
  if (message) return message;
  if (Array.isArray(detail)) {
    const issues = detail
      .map((issue) => formatIssue(issue as ValidationIssue | string))
      .filter(Boolean);
    if (issues.length > 0) return issues.join("; ");
  }
  const fromErrors = formatErrorEntries(body.errors);
  if (fromErrors.length > 0) return fromErrors.join("; ");
  if (detail && typeof detail === "object") {
    try {
      return JSON.stringify(detail);
    } catch {
      // Fall through to the HTTP status.
    }
  }
  return `HTTP ${status}: ${statusText}`;
}

/**
 * Normalize a body's field errors into the shared `ApiFieldError` shape, in
 * the same precedence and order the app has always merged them: FastAPI
 * `detail` issues, then the canonical `errors` array/map, then a legacy
 * `fields` map. `ApiError.fields` groups these per field; `fieldErrorsOf`
 * keeps the legacy `Record<string, string>` view pages render.
 */
function collectFieldErrors(detail: unknown, errors: unknown, fields: unknown): ApiFieldError[] {
  const collected: ApiFieldError[] = [];
  const add = (field: string, code: string, message: string) => {
    if (!field || !message) return;
    collected.push({ field, code, detail: message });
  };

  if (Array.isArray(detail)) {
    for (const raw of detail) {
      if (!raw || typeof raw !== "object") continue;
      const issue = raw as ValidationIssue;
      const parts = (issue.loc ?? []).filter(
        (part) => part !== "body" && part !== "query" && part !== "path",
      );
      const message =
        typeof issue.msg === "string" && issue.msg
          ? issue.msg.replace(/^Value error,\s*/, "")
          : "Invalid value";
      add(parts.join("."), issue.type ?? "invalid", message);
    }
  }

  if (Array.isArray(errors)) {
    for (const raw of errors) {
      if (!raw || typeof raw !== "object") continue;
      const entry = raw as { field?: unknown; detail?: unknown; message?: unknown; code?: unknown };
      const key = stringValue(entry.field);
      const message = stringValue(entry.detail) ?? stringValue(entry.message);
      if (key && message) add(key, stringValue(entry.code) ?? "invalid", message);
    }
  } else if (errors && typeof errors === "object") {
    for (const [key, value] of Object.entries(errors as Record<string, unknown>)) {
      const message =
        stringValue(value) ??
        (value && typeof value === "object"
          ? (stringValue((value as { detail?: unknown }).detail) ??
            stringValue((value as { message?: unknown }).message))
          : undefined);
      if (message) add(key, "invalid", message);
    }
  }

  if (fields && typeof fields === "object" && !Array.isArray(fields)) {
    for (const [key, value] of Object.entries(fields as Record<string, unknown>)) {
      const message = stringValue(value);
      if (message) add(key, "invalid", message);
    }
  }

  return collected;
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

function buildApiError(
  response: Response,
  body: ApiErrorBody,
  suppressUnauthorized: boolean,
  fallbackMessage?: string,
): ApiError {
  if (response.status === 401 && !suppressUnauthorized) {
    emitUnauthorized();
  }
  const formatted = formatApiError(body, response.status, response.statusText);
  const isHttpFallback = formatted === `HTTP ${response.status}: ${response.statusText}`;
  return new ApiError({
    status: response.status,
    code: stringValue(body.code),
    message: isHttpFallback && fallbackMessage ? fallbackMessage : formatted,
    title: stringValue(body.title),
    detail: typeof body.detail === "string" ? body.detail : undefined,
    errors: collectFieldErrors(body.detail, body.errors, body.fields),
    requestId: stringValue(body.request_id),
    body,
    url: response.url || undefined,
  });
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
      parseError: (response, body) =>
        buildApiError(
          response,
          normalizeErrorBody(body),
          suppressUnauthorized,
          response.status === 401 ? "unauthenticated" : undefined,
        ),
      // One-shot CSRF retry: the rejected response carries a freshly minted
      // token cookie, so re-reading it recovers from secret rotation /
      // partial cookie clearing. A second 403 is surfaced as the error.
      retry: ({ error, init: retryInit }) => {
        if (!isMutating) return false;
        const body = normalizeErrorBody(error.body);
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
