import { Alert, Badge, StatusBadge, type StatusBadgeProps } from "@ui";
import { AlertCircle, CheckCircle2, Info } from "lucide-react";
import type { IntegrationConnection } from "../../api/integrations";
import { formatTimestamp } from "../../lib/utils";

const STATE_LABELS: Record<string, string> = {
  ok: "Connected",
  disabled: "Disabled",
  disconnected: "Disconnected",
  circuit_open: "Circuit open",
  half_open: "Half-open",
  unconfigured: "Unconfigured",
};

export const CONNECTION_STATE_TONES: NonNullable<StatusBadgeProps["toneMap"]> = {
  ok: "success",
  disabled: "neutral",
  disconnected: "danger",
  circuit_open: "warning",
  half_open: "warning",
  unconfigured: "neutral",
};

export function connectionStateLabel(state: string): string {
  return Object.hasOwn(STATE_LABELS, state) ? STATE_LABELS[state] : state;
}

function hasCapability(capabilities: readonly string[] | undefined, capability: string): boolean {
  return capabilities?.includes(capability) ?? false;
}

export function connectionNextStep(
  connection: IntegrationConnection,
  integrationName: string,
  capabilities: readonly string[] = [],
): string {
  const canDeliver =
    hasCapability(capabilities, "manual_push") ||
    hasCapability(capabilities, "reconcile_after_sync");
  const canTest = hasCapability(capabilities, "test_connection");
  if (!connection.configured || connection.state === "unconfigured") {
    return canTest
      ? `Enter the ${integrationName} connection details, test the connection, and save.`
      : `Enter the ${integrationName} connection details and save.`;
  }
  switch (connection.state) {
    case "disabled":
      return canDeliver
        ? "The connection is disabled. Enable it and save to resume deliveries."
        : "The connection is disabled. Enable it and save.";
    case "disconnected":
      return "The connection was disconnected and its stored credentials were cleared. Re-enter credentials and enable it to reconnect.";
    case "circuit_open":
      return "Deliveries are paused after repeated failures. Fix the cause, then retry or wait for the cooldown.";
    case "half_open":
      return "The connection is probing the peer to confirm recovery.";
    default:
      if (
        connection.last_error_code ||
        connection.last_error_summary ||
        connection.last_reconcile?.error_code ||
        connection.last_reconcile?.state === "dead"
      ) {
        return "Review the last error, fix the cause, then try again.";
      }
      return canDeliver
        ? "The connection is healthy. Deliveries run when enabled."
        : "The connection is healthy.";
  }
}

interface ConnectionStatusBannerProps {
  connection: IntegrationConnection;
  integrationName: string;
  capabilities?: readonly string[];
  nextStep?: (connection: IntegrationConnection, integrationName: string) => string;
}

const MAX_RECONCILE_COUNTER_ENTRIES = 12;
const MAX_RECONCILE_WARNINGS = 5;
const MAX_WARNING_LENGTH = 300;

function boundedReconcileCounters(
  values: Record<string, number> | undefined,
): Array<[string, number]> {
  return Object.entries(values ?? {})
    .filter(([, count]) => typeof count === "number" && Number.isFinite(count))
    .sort(([a], [b]) => a.localeCompare(b))
    .slice(0, MAX_RECONCILE_COUNTER_ENTRIES);
}

function boundedWarnings(warnings: string[] | undefined): string[] {
  return (warnings ?? [])
    .map((warning) => String(warning).trim())
    .filter(Boolean)
    .slice(0, MAX_RECONCILE_WARNINGS)
    .map((warning) =>
      warning.length > MAX_WARNING_LENGTH
        ? `${warning.slice(0, MAX_WARNING_LENGTH - 1)}…`
        : warning,
    );
}

function formatCounters(entries: Array<[string, number]>): string {
  return entries.map(([name, count]) => `${name}: ${count}`).join(", ");
}

export function ConnectionStatusBanner({
  connection,
  integrationName,
  capabilities = [],
  nextStep: nextStepFor,
}: ConnectionStatusBannerProps) {
  const state = connection.state || "unknown";
  const stateLabel = connectionStateLabel(state);
  const nextStep = nextStepFor
    ? nextStepFor(connection, integrationName)
    : connectionNextStep(connection, integrationName, capabilities);
  const reconcile = connection.last_reconcile;
  const showDeliveries = hasCapability(capabilities, "reconcile_after_sync") || reconcile != null;
  const showManagedTasks = hasCapability(capabilities, "track_tasks");
  const errorCode = connection.last_error_code ?? reconcile?.error_code ?? null;
  const hasError = Boolean(errorCode || connection.last_error_summary);
  const taskCounts = Object.entries(connection.managed_task_counts ?? {}).sort(([a], [b]) =>
    a.localeCompare(b),
  );
  const reconcileCounts = boundedReconcileCounters(reconcile?.counts);
  const reconcileSkipped = boundedReconcileCounters(reconcile?.skipped);
  const reconcileWarnings = boundedWarnings(reconcile?.warnings);
  const lastAddRun = connection.last_add_run ?? null;
  const lastAddRunCounts = boundedReconcileCounters(lastAddRun?.counts);
  const lastAddRunSummary = lastAddRun
    ? lastAddRunCounts.length > 0
      ? formatCounters(lastAddRunCounts)
      : "No artists"
    : null;

  return (
    <div className="space-y-3" data-testid="connection-status">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span className="font-medium text-fg">State</span>
        <StatusBadge status={state} label={stateLabel} toneMap={CONNECTION_STATE_TONES} />
        {errorCode && <Badge variant="danger">{errorCode}</Badge>}
      </div>

      <dl className="grid gap-2 text-xs text-fg-muted sm:grid-cols-2">
        <div>
          <dt className="font-medium text-fg">Last success</dt>
          <dd>
            {connection.last_success_at ? formatTimestamp(connection.last_success_at) : "Never"}
          </dd>
        </div>
        <div>
          <dt className="font-medium text-fg">Last used</dt>
          <dd>{connection.last_used_at ? formatTimestamp(connection.last_used_at) : "Never"}</dd>
        </div>
        {showManagedTasks && (
          <div>
            <dt className="font-medium text-fg">Managed tasks</dt>
            <dd>
              {taskCounts.length > 0
                ? taskCounts.map(([taskState, count]) => `${taskState}: ${count}`).join(", ")
                : "None"}
            </dd>
          </div>
        )}
        {showDeliveries && (
          <div>
            <dt className="font-medium text-fg">Latest delivery</dt>
            <dd>
              {reconcile
                ? [
                    reconcile.delivery_id != null ? `#${reconcile.delivery_id}` : null,
                    reconcile.kind,
                    reconcile.state,
                    `${reconcile.attempts} attempt${reconcile.attempts === 1 ? "" : "s"}`,
                    reconcile.error_code,
                  ]
                    .filter(Boolean)
                    .join(" · ")
                : "No deliveries yet"}
            </dd>
          </div>
        )}
        {showDeliveries && reconcileCounts.length > 0 && (
          <div>
            <dt className="font-medium text-fg">Reconcile counts</dt>
            <dd>{formatCounters(reconcileCounts)}</dd>
          </div>
        )}
        {showDeliveries && reconcileSkipped.length > 0 && (
          <div>
            <dt className="font-medium text-fg">Reconcile skipped</dt>
            <dd>{formatCounters(reconcileSkipped)}</dd>
          </div>
        )}
        {lastAddRun && (
          <div>
            <dt className="font-medium text-fg">Last add run</dt>
            <dd>
              {[
                lastAddRun.run_id != null ? `#${lastAddRun.run_id}` : null,
                lastAddRun.state,
                lastAddRunSummary,
                lastAddRun.error_code,
              ]
                .filter(Boolean)
                .join(" · ")}
            </dd>
          </div>
        )}
      </dl>

      {showDeliveries && reconcileWarnings.length > 0 && (
        <Alert variant="warning" role="status" className="flex gap-2">
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          <div className="space-y-1 text-sm">
            <p className="font-medium">Reconcile warnings</p>
            <ul className="list-disc space-y-1 pl-4">
              {reconcileWarnings.map((warning) => (
                <li key={warning}>{warning}</li>
              ))}
            </ul>
          </div>
        </Alert>
      )}

      {hasError && (
        <Alert variant="error" role="status" className="flex gap-2">
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          <div className="space-y-1 text-sm">
            <p className="font-medium">Last error</p>
            {connection.last_error_summary ? (
              <p>{connection.last_error_summary}</p>
            ) : (
              <p>{errorCode}</p>
            )}
          </div>
        </Alert>
      )}

      {showDeliveries && state === "ok" && !hasError && reconcile?.state === "done" ? (
        <Alert variant="success" role="status" className="flex gap-2">
          <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          <p className="text-sm">Last delivery completed successfully.</p>
        </Alert>
      ) : null}

      <Alert variant="info" role="status" className="flex gap-2">
        <Info className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
        <p className="text-sm">
          <span className="font-medium">Next step: </span>
          {nextStep}
        </p>
      </Alert>
    </div>
  );
}
