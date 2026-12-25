import { Badge, StatusBadge } from "@ui";
import type { IntegrationConnection, IntegrationOut } from "../../api/integrations";
import { ConnectionStatusBanner, connectionStateLabel } from "./ConnectionStatusBanner";

interface ConnectionCardHeaderProps {
  integration: IntegrationOut;
  connection: IntegrationConnection;
  nextStep?: (connection: IntegrationConnection, integrationName: string) => string;
}

/** Connection identity, state badge and status banner. */
export function ConnectionCardHeader({
  integration,
  connection,
  nextStep,
}: ConnectionCardHeaderProps) {
  const state = connection.state || "unknown";
  return (
    <>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="text-section-title text-fg">{connection.target_name}</h3>
          <p className="mt-1 text-xs text-fg-muted">
            {integration.display_name} connection for {connection.target_name}
            {connection.created_by ? ` · configured by ${connection.created_by}` : ""}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <StatusBadge
            status={state}
            label={connectionStateLabel(state)}
            toneMap={{
              ok: "success",
              disabled: "neutral",
              disconnected: "danger",
              circuit_open: "warning",
              half_open: "warning",
              unconfigured: "neutral",
            }}
          />
          <Badge variant={connection.configured ? "info" : "neutral"}>
            Revision {connection.revision}
          </Badge>
        </div>
      </div>

      <ConnectionStatusBanner
        connection={connection}
        integrationName={integration.display_name}
        capabilities={integration.capabilities}
        nextStep={nextStep}
      />
    </>
  );
}
