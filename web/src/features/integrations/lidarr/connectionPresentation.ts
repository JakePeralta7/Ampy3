/**
 * Lidarr-specific presentation copy kept with the Lidarr renderer so the
 * shared metadata-driven connection card stays capability-neutral.
 */
import type { IntegrationConnection } from "../../../api/integrations";
import type { ConnectionActionMessages } from "../useConnectionActions";

export const LIDARR_CONNECTION_MESSAGES: ConnectionActionMessages = {
  confirmAbandonSaved:
    "Connection saved. Pending artist-add runs for the previous Lidarr server were retired.",
  disconnected: "Connection disconnected. The stored API key was cleared.",
};

export function lidarrConnectionNextStep(
  connection: IntegrationConnection,
  integrationName: string,
): string {
  if (!connection.configured || connection.state === "unconfigured") {
    return `Enter the ${integrationName} URL and API key, test the connection, choose a root folder and profiles, and save.`;
  }
  switch (connection.state) {
    case "disabled":
      return "The connection is disabled. Enable it and save to preview unmatched artists and add them to Lidarr.";
    case "disconnected":
      return "The connection was disconnected and its stored API key was cleared. Re-enter the API key and enable the connection to reconnect.";
    case "circuit_open":
      if (connection.last_error_code === "credential_rejected") {
        return "Lidarr rejected the API key. Update the API key and save, then preview unmatched artists again.";
      }
      return "Lidarr operations are paused by the circuit breaker. Review the last error and update the connection before trying again.";
    case "half_open":
      return "The connection is half-open; the next request probes Lidarr to confirm recovery.";
    default:
      if (connection.last_error_code || connection.last_error_summary) {
        return "Review the last error, fix the cause, then preview unmatched artists again.";
      }
      return "The connection is healthy. Preview unmatched artists to add missing artists to Lidarr.";
  }
}
