import { Button } from "@ui";
import { Plug, RefreshCw } from "lucide-react";

interface ConnectionOperationsProps {
  hasCapability: (capability: string) => boolean;
  canOperate: boolean;
  configured: boolean;
  saving: boolean;
  testing: boolean;
  pushing: boolean;
  retrying: boolean;
  disconnecting: boolean;
  showPushAction?: boolean;
  showRetryAction?: boolean;
  onTest: () => void;
  onPush: () => void;
  onRetry: () => void;
  onDisconnect: () => void;
}

/** Secondary connection operations (test, push, retry, disconnect). */
export function ConnectionOperations({
  hasCapability,
  canOperate,
  configured,
  saving,
  testing,
  pushing,
  retrying,
  disconnecting,
  showPushAction = true,
  showRetryAction = true,
  onTest,
  onPush,
  onRetry,
  onDisconnect,
}: ConnectionOperationsProps) {
  return (
    <div className="flex flex-wrap items-center gap-3 border-t border-border pt-4">
      {hasCapability("test_connection") && (
        <Button
          type="button"
          variant="secondary"
          icon={<Plug size={14} />}
          onClick={onTest}
          disabled={testing || saving}
        >
          {testing ? "Testing…" : "Test connection"}
        </Button>
      )}
      {showPushAction && hasCapability("manual_push") && (
        <Button
          type="button"
          variant="secondary"
          onClick={onPush}
          disabled={!canOperate || pushing || saving}
          title={
            canOperate
              ? "Queue a manual push now"
              : "Enable the connection and save required credentials before pushing"
          }
        >
          {pushing ? "Pushing…" : "Push unmatched now"}
        </Button>
      )}
      {showRetryAction &&
        (hasCapability("manual_push") || hasCapability("reconcile_after_sync")) && (
          <Button
            type="button"
            variant="secondary"
            icon={<RefreshCw size={14} />}
            onClick={onRetry}
            disabled={!canOperate || retrying || saving}
            title={
              canOperate
                ? "Reset failed deliveries to pending"
                : "Enable the connection and save required credentials before retrying"
            }
          >
            {retrying ? "Retrying…" : "Retry"}
          </Button>
        )}
      {configured && (
        <Button
          type="button"
          variant="danger-outline"
          onClick={onDisconnect}
          disabled={disconnecting || saving}
        >
          {disconnecting ? "Disconnecting…" : "Disconnect"}
        </Button>
      )}
    </div>
  );
}
