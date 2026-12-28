import { Card, Skeleton } from "@ui";
import { Plug } from "lucide-react";
import type { IntegrationOut } from "../api/integrations";
import { SettingsPageLayout } from "../components/Settings/SettingsPageLayout";
import { ErrorBanner } from "../components/ui/ErrorBanner";
import { GenericConnectionCard } from "../features/integrations/GenericConnectionCard";
import {
  type IntegrationRendererRegistry,
  integrationRendererRegistry,
} from "../features/integrations/rendererRegistry";
import { useIntegrationConnections, useIntegrations } from "../hooks/useIntegrations";
import { getErrorMessage } from "../lib/utils";

function IntegrationSection({
  integration,
  rendererRegistry,
}: {
  integration: IntegrationOut;
  rendererRegistry: IntegrationRendererRegistry;
}) {
  const { data, isLoading, error, refetch } = useIntegrationConnections(integration.id);
  const headingId = `integration-${integration.id}-heading`;
  const ConnectionCard = rendererRegistry.get(integration.id) ?? GenericConnectionCard;
  const isGlobal = integration.scope === "global";

  return (
    <section aria-labelledby={headingId} className="space-y-4">
      <div>
        <h2 id={headingId} className="text-section-title text-fg">
          {integration.display_name}
        </h2>
        <p className="mt-1 text-xs text-fg-muted">
          {isGlobal
            ? `One ${integration.display_name} server is shared by all sync targets. Settings fields are rendered from the integration's metadata.`
            : "Configure one connection per sync target. Settings fields are rendered from the integration's metadata."}
        </p>
      </div>

      {isLoading && (
        <div
          className="space-y-3"
          role="status"
          aria-label={`Loading ${integration.display_name} connections`}
        >
          <Skeleton className="h-48" />
          {!isGlobal && <Skeleton className="h-48" />}
        </div>
      )}

      {error && (
        <ErrorBanner
          error={getErrorMessage(error, `Failed to load ${integration.display_name} connections`)}
          onRetry={() => void refetch()}
        />
      )}

      {!isLoading && !error && data && data.length === 0 && (
        <Card variant="bordered" padding="lg">
          <p className="text-sm text-fg-muted">
            {isGlobal
              ? `No ${integration.display_name} connection is available.`
              : "No sync targets are registered yet."}
          </p>
        </Card>
      )}

      {data?.map((connection) => (
        <ConnectionCard
          key={`${integration.id}:${connection.target_id}`}
          integration={integration}
          connection={connection}
          onReload={() => refetch()}
        />
      ))}
    </section>
  );
}

export interface ConnectionsSettingsPageProps {
  rendererRegistry?: IntegrationRendererRegistry;
}

export function ConnectionsSettingsPage({
  rendererRegistry = integrationRendererRegistry,
}: ConnectionsSettingsPageProps = {}) {
  const { data: integrations, isLoading, error, refetch } = useIntegrations();

  if (isLoading) {
    return (
      <SettingsPageLayout
        title="Connections"
        subtitle="Connect Ampy3 to external apps"
        icon={<Plug size={28} className="text-fg-muted" />}
      >
        <div className="space-y-4">
          <Skeleton className="h-8 w-48" />
          <Skeleton className="h-64" />
        </div>
      </SettingsPageLayout>
    );
  }

  return (
    <SettingsPageLayout
      title="Connections"
      subtitle="Connect Ampy3 to external apps"
      icon={<Plug size={28} className="text-fg-muted" />}
      maxWidth="md"
    >
      <div className="space-y-8">
        {error && (
          <ErrorBanner
            error={getErrorMessage(error, "Failed to load integrations")}
            onRetry={() => void refetch()}
          />
        )}

        {!error && integrations && integrations.length === 0 && (
          <Card variant="bordered" padding="lg">
            <p className="text-sm text-fg-muted">No integrations are available.</p>
          </Card>
        )}

        {integrations?.map((integration) => (
          <IntegrationSection
            key={integration.id}
            integration={integration}
            rendererRegistry={rendererRegistry}
          />
        ))}
      </div>
    </SettingsPageLayout>
  );
}
