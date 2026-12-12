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
