import { Alert, Button } from "@ui";
import { AlertCircle } from "lucide-react";

interface ErrorBannerProps {
  error: string | null | undefined;
  /** When provided, a Retry button re-runs the failed load. */
  onRetry?: () => void;
  retryLabel?: string;
}

/**
 * Inline, persistent surface for load errors: the single owner of the
 * message (callers that render this must not also toast the same failure).
 *
 * Kept instead of the shared ErrorState: callers pass already-formatted
 * load-failure strings (from getErrorMessage / fetch state), which this
 * banner renders verbatim inline beside a ghost Retry. ErrorState instead
 * sanitizes unknown errors to a generic message (with a technical-details
 * disclosure) and a fixed secondary "Try again" button — migrating would
 * either drop the specific messages or need a pass-through formatter and
 * would restyle every call site (Home, Sources, Targets, AuditLog,
 * MatchRules, SchedulesList, PlaylistDetails) for no behavior gain. The
 * primitives are still the shared Alert + Button.
 */
export function ErrorBanner({ error, onRetry, retryLabel = "Retry" }: ErrorBannerProps) {
  if (!error) return null;
  return (
    <Alert variant="error" className="flex items-center gap-3">
      <AlertCircle className="h-5 w-5 shrink-0" />
      <p className="flex-1 text-sm">{error}</p>
      {onRetry && (
        <Button type="button" variant="ghost" size="sm" onClick={onRetry}>
          {retryLabel}
        </Button>
      )}
    </Alert>
  );
}
