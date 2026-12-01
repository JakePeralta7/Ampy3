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
}

interface ValidationIssue {
  loc?: (string | number)[];
  msg?: string;
}

function formatApiError(detail: unknown, status: number, statusText: string): string {
  if (typeof detail === "string" && detail) return detail;
  if (Array.isArray(detail)) {
    const issues = detail
      .map((issue: ValidationIssue | string) => {
        if (typeof issue === "string") return issue;
        const location = issue.loc?.filter((part) => part !== "body").join(".");
        const message = issue.msg ?? "Invalid value";
        return location ? `${location}: ${message}` : message;
      })
      .filter(Boolean);
    if (issues.length > 0) return issues.join("; ");
  }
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
  const { timeout = 30000, ...fetchOptions } = options;
  const externalSignal = fetchOptions.signal;
  const url = `${API_BASE_URL}${endpoint}`;
  const controller = new AbortController();
  const abortFromCaller = () => controller.abort(externalSignal?.reason);

  if (externalSignal?.aborted) {
    controller.abort(externalSignal.reason);
  } else {
    externalSignal?.addEventListener("abort", abortFromCaller, { once: true });
  }
  const timeoutId = setTimeout(() => controller.abort(), timeout);

  try {
    const response = await fetch(url, {
      ...fetchOptions,
      signal: controller.signal,
      credentials: "include",
      headers: {
        "Content-Type": "application/json",
        ...fetchOptions.headers,
      },
    });

    if (!response.ok) {
      if (response.status === 401) {
        emitUnauthorized();
        throw new Error("unauthenticated");
      }
      const errorData = await response.json().catch(() => ({}));
      throw new Error(formatApiError(errorData.detail, response.status, response.statusText));
    }

    return await response.json();
  } catch (error) {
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
