import { Badge, StatusBadge } from "@ui";
import type { IntegrationConnection, IntegrationOut } from "../../api/integrations";
import {
  CONNECTION_STATE_TONES,
  ConnectionStatusBanner,
  connectionStateLabel,
} from "./ConnectionStatusBanner";

interface ConnectionCardHeaderProps {
  integration: IntegrationOut;
  connection: IntegrationConnection;
  nextStep?: (connection: IntegrationConnection, integrationName: string) => string;
  title?: string;
  subtitle?: string;
}

/** Connection identity, state badge and status banner. */
export function ConnectionCardHeader({
  integration,
  connection,
  nextStep,
  title,
  subtitle,
}: ConnectionCardHeaderProps) {
  const state = connection.state || "unknown";
  const heading = title ?? connection.target_name;
  const description =
    subtitle ??
    `${integration.display_name} connection for ${connection.target_name}${
      connection.created_by ? ` · configured by ${connection.created_by}` : ""
    }`;
  return (
    <>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="text-section-title text-fg">{heading}</h3>
          <p className="mt-1 text-xs text-fg-muted">{description}</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <StatusBadge
            status={state}
            label={connectionStateLabel(state)}
            toneMap={CONNECTION_STATE_TONES}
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
