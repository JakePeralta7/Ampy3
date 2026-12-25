/**
 * Dispatch-specific presentation copy kept with the Dispatch renderer so the
 * shared metadata-driven connection card and status banner stay capability-neutral.
 */
import type { IntegrationConnection } from "../../../api/integrations";
import type { ConnectionActionMessages } from "../useConnectionActions";

export const DISPATCH_CONNECTION_MESSAGES: ConnectionActionMessages = {
  confirmAbandonSaved:
    "Connection saved. Local managed tasks for the previous project were abandoned.",
  disconnected:
    "Connection disconnected. The stored secret was cleared and local managed tasks were abandoned.",
};

export function dispatchConnectionNextStep(
  connection: IntegrationConnection,
  integrationName: string,
): string {
  if (!connection.configured || connection.state === "unconfigured") {
    return `Enter the ${integrationName} connection details, test the connection, and save.`;
  }
  switch (connection.state) {
    case "disabled":
      return "The connection is disabled. Enable it and save to resume automatic pushes.";
    case "disconnected":
      return "The connection was disconnected and its stored secret was cleared. Re-enter credentials and enable it to reconnect.";
    case "circuit_open":
      return `Deliveries are paused by the circuit breaker. Fix the last error or update the token, then use Retry or wait for the cooldown.`;
    case "half_open":
      return "The delivery circuit is half-open; the next delivery probes the peer to confirm recovery.";
    default:
      if (
        connection.last_error_code ||
        connection.last_error_summary ||
        connection.last_reconcile?.error_code ||
        connection.last_reconcile?.state === "dead"
      ) {
        return "Review the last error, fix the cause, then use Retry to re-queue failed deliveries.";
      }
      return `The connection is healthy. Automatic ${integrationName} pushes run after completed syncs when enabled.`;
  }
}
