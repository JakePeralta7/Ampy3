/**
 * Top-level Missing Artists workspace. Always visible so operators can
 * discover the Lidarr workflow before configuring a connection; once Lidarr is
 * configured and enabled it auto-loads unmatched artists and exposes the
 * preview/approval/add tools.
 */
import { buttonVariants, Card, EmptyState, PageLayout, Skeleton } from "@ui";
import { Plug, UserRound } from "lucide-react";
import { Link } from "react-router-dom";
import { ErrorBanner } from "../components/ui/ErrorBanner";
import { isConnectionOperable } from "../features/integrations/connectionDraft";
import { lidarrConnectionNextStep } from "../features/integrations/lidarr/connectionPresentation";
import { LidarrMissingArtistsPanel } from "../features/integrations/lidarr/MissingArtistsPanel";
import { useIntegrationConnections, useIntegrations } from "../hooks/useIntegrations";
import { getErrorMessage } from "../lib/utils";

const LIDARR_ID = "lidarr";
const GLOBAL_TARGET_ID = "__global__";

function PageShell({ children }: { children: React.ReactNode }) {
  return (
    <PageLayout
      title="Missing Artists"
      subtitle="Preview unmatched artists from your synced playlists and add them to Lidarr"
      icon={<UserRound size={28} className="text-fg-muted" aria-hidden="true" />}
    >
      {children}
    </PageLayout>
  );
}

function NotReadyState({
  title,
  description,
  cta,
}: {
  title: string;
  description: string;
  cta: string;
}) {
  return (
    <Card variant="bordered" padding="lg">
      <EmptyState
        icon={<UserRound size={20} aria-hidden="true" />}
        title={title}
        description={description}
        action={
          <Link
            to="/settings/connections"
            className={buttonVariants({
              variant: "primary",
              size: "md",
              className: "pointer-coarse:touch-target",
            })}
          >
            <Plug size={16} aria-hidden="true" />
            {cta}
          </Link>
        }
      />
      <p className="mt-4 text-center text-xs text-fg-muted">
        Ampy3 syncing works without Lidarr. Adding a connection only enables the Missing Artists
        tools.
      </p>
    </Card>
  );
}

export function MissingArtistsPage() {
  const integrationsQuery = useIntegrations();
  const connectionsQuery = useIntegrationConnections(LIDARR_ID);
  const loading = integrationsQuery.isLoading || connectionsQuery.isLoading;
  const error = integrationsQuery.error ?? connectionsQuery.error;

  if (loading) {
    return (
      <PageShell>
        <div className="space-y-4" role="status" aria-label="Loading Lidarr connection">
          <Skeleton className="h-28" />
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
            <Skeleton className="h-24" />
            <Skeleton className="h-24" />
            <Skeleton className="h-24" />
            <Skeleton className="h-24" />
          </div>
          <Skeleton className="h-14" />
        </div>
      </PageShell>
    );
  }

  if (error) {
    return (
      <PageShell>
        <ErrorBanner
          error={getErrorMessage(error, "Failed to load Lidarr connection")}
          onRetry={() => {
            void integrationsQuery.refetch();
            void connectionsQuery.refetch();
          }}
        />
      </PageShell>
    );
  }

  const integration = integrationsQuery.data?.find((row) => row.id === LIDARR_ID);
  const connection =
    connectionsQuery.data?.find((row) => row.target_id === GLOBAL_TARGET_ID) ??
    connectionsQuery.data?.[0];

  const state = connection?.state ?? "unconfigured";
  const operable = Boolean(
    integration &&
      connection &&
      isConnectionOperable(connection, integration.config_fields) &&
      !["disabled", "disconnected", "unconfigured", "circuit_open"].includes(state),
  );

  if (!integration || !connection || !operable) {
    let title = "Lidarr isn't configured yet";
    let description =
      "Missing Artists compares artists from your synced playlists with Lidarr and lets you preview and add them. Configure your Lidarr server in Settings → Connections to get started.";
    let cta = "Configure Lidarr";

    if (connection && state === "disconnected") {
      title = "Lidarr is disconnected";
      description = lidarrConnectionNextStep(connection, "Lidarr");
      cta = "Open Lidarr settings";
    } else if (connection && state === "circuit_open") {
      title = "Lidarr operations are paused";
      description = lidarrConnectionNextStep(connection, "Lidarr");
      cta = "Open Lidarr settings";
    } else if (
      connection &&
      (state === "disabled" || (!connection.enabled && connection.configured))
    ) {
      title = "Lidarr connection is disabled";
      description = lidarrConnectionNextStep(connection, "Lidarr");
      cta = "Open Lidarr settings";
    } else if (connection && (connection.configured || state !== "unconfigured")) {
      title = "Finish Lidarr setup";
      description =
        "Review the Lidarr connection in Settings → Connections and save the required fields before using Missing Artists.";
      cta = "Open Lidarr settings";
    }

    return (
      <PageShell>
        <NotReadyState title={title} description={description} cta={cta} />
      </PageShell>
    );
  }

  return (
    <PageShell>
      <LidarrMissingArtistsPanel integrationId={integration.id} connection={connection} />
    </PageShell>
  );
}
