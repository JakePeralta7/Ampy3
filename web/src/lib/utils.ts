export function formatTimestamp(iso: string): string {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleString("en-US", {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

export function getErrorMessage(err: unknown, fallback = "An error occurred"): string {
  if (err instanceof Error) return err.message;
  if (typeof err === "string") return err;
  if (
    typeof err === "object" &&
    err !== null &&
    "message" in err &&
    typeof (err as Record<string, unknown>).message === "string"
  ) {
    return (err as Record<string, string>).message;
  }
  return fallback;
}

/**
 * Short span in whole minutes: "45m", "2h 10m", "3d".
 *
 * Single source for the relative-time formatters below (the formatBytes-style
 * helper each host keeps re-deriving): callers decide the rounding of their
 * input and whether the minute remainder is useful.
 */
function formatMinutesShort(
  totalMinutes: number,
  { withRemainder = true }: { withRemainder?: boolean } = {},
): string {
  if (totalMinutes < 60) return `${totalMinutes}m`;
  const hours = Math.floor(totalMinutes / 60);
  if (hours < 24) {
    const minutes = totalMinutes % 60;
    return withRemainder && minutes > 0 ? `${hours}h ${minutes}m` : `${hours}h`;
  }
  return `${Math.floor(hours / 24)}d`;
}

export function formatNextSync(nextSyncAt: string | null): string {
  if (!nextSyncAt) return "N/A";
  const now = new Date();
  const next = new Date(nextSyncAt);
  const diffMs = next.getTime() - now.getTime();
  if (diffMs <= 0) return "Due now";
  return `in ${formatMinutesShort(Math.round(diffMs / 60000))}`;
}

export function formatDuration(seconds: number | null | undefined): string {
  if (!seconds || seconds <= 0) return "—";
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

export function formatDurationMs(ms: number | null | undefined): string {
  if (!ms || ms <= 0) return "—";
  return formatDuration(Math.floor(ms / 1000));
}

export function formatRelativeTime(iso: string | null): string {
  if (!iso) return "Never";
  const now = new Date();
  const then = new Date(iso);
  const diffMs = now.getTime() - then.getTime();
  const diffSec = Math.floor(diffMs / 1000);
  if (diffSec < 60) return "just now";
  return `${formatMinutesShort(Math.floor(diffSec / 60), { withRemainder: false })} ago`;
}
