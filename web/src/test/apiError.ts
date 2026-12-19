import { ApiError } from "@ui/lib/http";

/**
 * Test factory for the shared ApiError with the app's legacy constructor
 * shape (message, status, fieldErrors). Field errors become canonical
 * `errors` entries so `fieldErrorsOf` renders the same per-field map.
 */
export function makeApiError(
  message: string,
  status: number,
  fieldErrors: Record<string, string> = {},
  options: { code?: string; requestId?: string; title?: string } = {},
): ApiError {
  return new ApiError({
    message,
    status,
    code: options.code,
    requestId: options.requestId,
    title: options.title,
    errors: Object.entries(fieldErrors).map(([field, detail]) => ({
      field,
      code: "invalid",
      detail,
    })),
  });
}
