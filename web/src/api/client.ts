/**
 * Unified HTTP client for API communication.
 *
 * Handles base configuration, error handling, and request/response intercepting.
 * All API calls should use this client or services built on top of it.
 */

import { emitUnauthorized } from "../lib/authEvents";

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

function buildApiError(response: Response, body: ApiErrorBody, fallbackMessage?: string): ApiError {
  const formatted = formatApiError(body, response.status, response.statusText);
  const isHttpFallback = formatted === `HTTP ${response.status}: ${response.statusText}`;
  return new ApiError(
    isHttpFallback && fallbackMessage ? fallbackMessage : formatted,
    response.status,
    extractFieldErrors(body.detail, body.errors, body.fields),
    {
      code: stringValue(body.code),
      requestId: stringValue(body.request_id),
      title: stringValue(body.title),
    },
  );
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
 * Extract field-keyed validation messages from an error payload.
 *
 * Accepts the canonical `errors` array (`{field, code, detail}`), the legacy
 * `errors` / `fields` maps, and FastAPI's `detail` issue array with a `loc`
 * path. Pages use these to render inline field errors and an accessible
 * summary; the raw `detail` string remains the fallback.
 */
export function extractFieldErrors(
  detail: unknown,
  errors?: unknown,
  fields?: unknown,
): Record<string, string> {
  const fieldErrors: Record<string, string> = {};
  const merge = (key: string, message: string) => {
    if (!key || !message) return;
    fieldErrors[key] = fieldErrors[key] ? `${fieldErrors[key]}; ${message}` : message;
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
      merge(parts.join("."), message);
    }
  }

  if (Array.isArray(errors)) {
    for (const raw of errors) {
      if (!raw || typeof raw !== "object") continue;
      const entry = raw as { field?: unknown; detail?: unknown; message?: unknown };
      const key = stringValue(entry.field);
      const message = stringValue(entry.detail) ?? stringValue(entry.message);
      if (key && message) merge(key, message);
    }
  } else if (errors && typeof errors === "object") {
    for (const [key, value] of Object.entries(errors as Record<string, unknown>)) {
      const message =
        stringValue(value) ??
        (value && typeof value === "object"
          ? (stringValue((value as { detail?: unknown }).detail) ??
            stringValue((value as { message?: unknown }).message))
          : undefined);
      if (message) merge(key, message);
    }
  }

  if (fields && typeof fields === "object" && !Array.isArray(fields)) {
    for (const [key, value] of Object.entries(fields as Record<string, unknown>)) {
      const message = stringValue(value);
      if (message) merge(key, message);
    }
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

/**
 * Error raised for a non-2xx response, carrying the HTTP status so callers can
 * branch on 404/409/422 instead of matching message strings.
 */
export interface ApiErrorOptions {
  code?: string;
  requestId?: string;
  title?: string;
}

export class ApiError extends Error {
  readonly status: number;
  readonly fieldErrors: Record<string, string>;
  /** Stable machine-readable code from the canonical problem envelope. */
  readonly code?: string;
  /** Server correlation id, when the response carried one. */
  readonly requestId?: string;
  /** Canonical problem title, when the response carried one. */
  readonly title?: string;

  constructor(
    message: string,
    status: number,
    fieldErrors: Record<string, string> = {},
    options: ApiErrorOptions = {},
  ) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.fieldErrors = fieldErrors;
    this.code = options.code;
    this.requestId = options.requestId;
    this.title = options.title;
  }
}

/**
 * Query retry policy (harmonized with Gateway/Dispatch/Plogger):
 * deterministic 4xx client errors are never retried; transient failures
 * (5xx responses and non-ApiError throws such as network failures) retry
 * at most twice. TanStack passes the count of failures so far, starting
 * at 0.
 */
export function shouldRetryQuery(failureCount: number, error: Error): boolean {
  if (error instanceof ApiError && error.status >= 400 && error.status < 500) return false;
  return failureCount < 2;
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
 * @returns Response from the server
 * @throws Error if the request fails
 */
export async function apiRequest<T = unknown>(
  endpoint: string,
  options: FetchOptions = {},
): Promise<T> {
  const { timeout = 30000, suppressUnauthorized = false, ...fetchOptions } = options;
  // Double-submit CSRF: echo the token cookie on state-changing requests.
  const method = (fetchOptions.method ?? "GET").toUpperCase();
  const isMutating = method !== "GET" && method !== "HEAD";
  const externalSignal = fetchOptions.signal;
  const url = `${API_BASE_URL}${endpoint}`;
  const controller = new AbortController();
  const abortFromCaller = () => controller.abort(externalSignal?.reason);

  if (externalSignal?.aborted) {
    controller.abort(externalSignal.reason);
  } else {
    externalSignal?.addEventListener("abort", abortFromCaller, { once: true });
  }
  let timedOut = false;
  const timeoutId = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeout);

  try {
    // The loop runs at most twice: a CSRF 403 carries a freshly minted
    // token cookie, so re-reading the cookie and retrying exactly once
    // recovers from secret rotation / partial cookie clearing. Any other
    // failure — including a second CSRF 403 — surfaces as an ApiError.
    for (let attempt = 0; ; attempt++) {
      const csrfToken = isMutating ? readCookie(CSRF_COOKIE) : null;
      const response = await fetch(url, {
        ...fetchOptions,
        signal: controller.signal,
        credentials: "include",
        headers: {
          "Content-Type": "application/json",
          ...(csrfToken ? { "X-CSRF-Token": csrfToken } : {}),
          ...fetchOptions.headers,
        },
      });

      if (!response.ok) {
        const errorData = (await response.json().catch(() => ({}))) as ApiErrorBody;
        if (response.status === 401) {
          if (!suppressUnauthorized) emitUnauthorized();
          throw buildApiError(response, errorData, "unauthenticated");
        }
        if (
          response.status === 403 &&
          attempt === 0 &&
          isMutating &&
          (isCsrfRejection(errorData.detail) || errorData.code === "csrf_error")
        ) {
          continue;
        }
        throw buildApiError(response, errorData);
      }

      return await response.json();
    }
  } catch (error) {
    if (isAbortError(error)) {
      throw new Error(
        timedOut ? `Request timed out after ${Math.round(timeout / 1000)}s` : "Request cancelled",
      );
    }
    if (error instanceof Error) {
      throw error;
    }
    throw new Error("Unknown API error occurred");
  } finally {
    clearTimeout(timeoutId);
    externalSignal?.removeEventListener("abort", abortFromCaller);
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
