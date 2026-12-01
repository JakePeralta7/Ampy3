/**
 * Guards for values rendered into `href` or `src` attributes.
 *
 * API responses can contain provider-supplied URLs. Allow only http(s) so a
 * hostile value cannot turn a link into `javascript:` or an image into a
 * `data:` payload. Relative paths resolve against the app origin and are safe.
 */

export function isSafeHttpUrl(value: string | null | undefined): value is string {
  if (!value?.trim()) return false;
  try {
    const url = new URL(value, window.location.origin);
    return url.protocol === "http:" || url.protocol === "https:";
  } catch {
    return false;
  }
}

/** Returns a provider image URL only when it uses an allowed scheme. */
export function safeImageUrl(value: string | null | undefined): string | undefined {
  return isSafeHttpUrl(value) ? value : undefined;
}
