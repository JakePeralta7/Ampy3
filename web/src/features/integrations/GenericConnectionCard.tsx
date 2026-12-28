/**
 * Metadata-driven fallback connection card for integrations without a
 * registered custom renderer. Fields come from `config_fields`; the standard
 * test/push/retry/disconnect operations come from `capabilities` and the
 * connection state, never from integration-id branches.
 *
 * Registered renderers customize it through optional props (next-step copy,
 * action messages, project/test metadata, confirmation copy and an extra
 * details slot) instead of duplicating the card markup.
 */
import { Button, Card, ConfirmDialog, SettingsSaveBar, Switch } from "@ui";
import { RefreshCw } from "lucide-react";
import type { ReactNode } from "react";
import type {
  IntegrationConnection,
  IntegrationOut,
  IntegrationStatusOption,
} from "../../api/integrations";
import { SettingsAlerts } from "../../components/Settings/SettingsAlerts";
import { useRegisterSettingsDraft } from "../../components/Settings/SettingsDraftGuard";
import { ConnectionCardHeader } from "./ConnectionCardHeader";
import { ConnectionFields } from "./ConnectionFields";
import { ConnectionOperations } from "./ConnectionOperations";
import { ConnectionTestResult } from "./ConnectionTestResult";
import { isConnectionOperable } from "./connectionDraft";
import type { IntegrationRendererProps } from "./rendererRegistry";
import { type ConnectionActionMessages, useConnectionActions } from "./useConnectionActions";
import type { ConnectionDraftState } from "./useConnectionDraft";
import { useConnectionDraft } from "./useConnectionDraft";

function sanitizeIdPart(value: string): string {
  return value.replace(/[^a-zA-Z0-9_-]/g, "-").toLowerCase();
}

export interface ConnectionCardCopy {
  changeTitle: (integrationName: string) => string;
  changeMessage: (integrationName: string) => string;
  changeConfirmLabel: string;
  disconnectTitle: (targetName: string) => string;
  disconnectMessage: (integrationName: string, targetName: string) => string;
  previewPushDescription?: (integrationName: string) => string;
}

const DEFAULT_COPY: ConnectionCardCopy = {
  changeTitle: (integrationName) => `Change ${integrationName} settings?`,
  changeMessage: (integrationName) =>
    `Changing this value may abandon state recorded for the previous ${integrationName} configuration.`,
  changeConfirmLabel: "Change and save",
  disconnectTitle: (targetName) => `Disconnect ${targetName}?`,
  disconnectMessage: (integrationName, targetName) =>
    `Disconnecting clears any stored credentials and disables the ${integrationName} connection for ${targetName}.`,
  previewPushDescription: (integrationName) =>
    `Enable connection turns on ${integrationName} unmatched-artist lookups and artist-add operations. Automatic ${integrationName} adds after sync are not available yet.`,
};

export interface ConnectionCardDetailsContext {
  integration: IntegrationOut;
  connection: IntegrationConnection;
  statusOptions: IntegrationStatusOption[];
  hasCapability: (capability: string) => boolean;
  draftState: ConnectionDraftState;
  canOperate: boolean;
  fieldDomId: (key: string) => string;
}

export interface GenericConnectionCardProps extends IntegrationRendererProps {
  nextStep?: (connection: IntegrationConnection, integrationName: string) => string;
  messages?: Partial<ConnectionActionMessages>;
  showProjectMetadata?: boolean;
  renderDetails?: (context: ConnectionCardDetailsContext) => ReactNode;
  copy?: Partial<ConnectionCardCopy>;
  headerTitle?: string;
  headerSubtitle?: string;
  showAutoPush?: boolean;
}

export function GenericConnectionCard({
  integration,
  connection,
  onReload,
  nextStep,
  messages,
  showProjectMetadata = false,
  renderDetails,
  copy,
  headerTitle,
  headerSubtitle,
  showAutoPush: showAutoPushProp,
}: GenericConnectionCardProps) {
  const fields = integration.config_fields;
  const cardPrefix = `${sanitizeIdPart(integration.id)}-${sanitizeIdPart(connection.target_id)}`;
  const fieldDomId = (key: string) => `${cardPrefix}-${sanitizeIdPart(key)}`;
  const resolvedCopy: ConnectionCardCopy = { ...DEFAULT_COPY, ...copy };
  const hasCapability = (capability: string) => integration.capabilities.includes(capability);
  const hasPreviewPush = hasCapability("preview_push");
  const showAutoPush = showAutoPushProp ?? !hasPreviewPush;

  const draft = useConnectionDraft({ connection, fields });
  const actions = useConnectionActions({
    integrationId: integration.id,
    connection,
    draft,
    onReload,
    messages,
    lockAutoPushOff: !showAutoPush,
  });

  useRegisterSettingsDraft(
    `connection:${integration.id}:${connection.target_id}`,
    `${integration.display_name} connection`,
    draft.dirty,
    draft.resetDraft,
  );

  const canOperate = isConnectionOperable(connection, fields);

  return (
    <Card variant="bordered" padding="lg" className="space-y-6">
      <ConnectionCardHeader
        integration={integration}
        connection={connection}
        nextStep={nextStep}
        title={headerTitle}
        subtitle={headerSubtitle}
      />

      <SettingsAlerts
        error={draft.error}
        success={Boolean(draft.successMessage)}
        successMessage={draft.successMessage ?? undefined}
      />

      {draft.conflict && (
        <div>
          <Button
            type="button"
            variant="secondary"
            icon={<RefreshCw size={14} />}
            onClick={() => void actions.handleReload()}
          >
            Reload connection
          </Button>
        </div>
      )}

      <form onSubmit={actions.handleSubmit} className="space-y-6" noValidate>
        <div className="flex flex-wrap gap-x-8 gap-y-3">
          <div className="flex items-center gap-2">
            <Switch
              id={`${cardPrefix}-enabled`}
              checked={draft.enabled}
              onCheckedChange={draft.setEnabled}
              disabled={actions.saving}
              aria-label={`Enable ${integration.display_name} for ${connection.target_name}`}
            />
            <label htmlFor={`${cardPrefix}-enabled`} className="text-sm text-fg">
              Enable connection
            </label>
          </div>
          {showAutoPush && (
            <div className="flex items-center gap-2">
              <Switch
                id={`${cardPrefix}-auto-push`}
                checked={draft.autoPush}
                onCheckedChange={draft.setAutoPush}
                disabled={actions.saving}
                aria-label={`Auto-push ${integration.display_name} for ${connection.target_name}`}
              />
              <label htmlFor={`${cardPrefix}-auto-push`} className="text-sm text-fg">
                Auto-push after sync
              </label>
            </div>
          )}
        </div>
        <p className="text-xs text-fg-muted">
          {showAutoPush
            ? "Enable connection turns on deliveries for this target. Auto-push queues a delivery after each completed sync when enabled."
            : (resolvedCopy.previewPushDescription?.(integration.display_name) ??
              DEFAULT_COPY.previewPushDescription?.(integration.display_name))}
        </p>

        <div className="space-y-5">
          <ConnectionFields
            fields={fields}
            connection={connection}
            draft={draft.draft}
            secretDrafts={draft.secretDrafts}
            fieldErrors={draft.fieldErrors}
            statusOptions={draft.statusOptions}
            testResult={draft.testResult}
            integrationName={integration.display_name}
            saving={actions.saving}
            fieldDomId={fieldDomId}
            onDraftFieldChange={draft.setDraftField}
            onSecretFieldChange={draft.setSecretField}
            onSecretClearChange={draft.setSecretClear}
          />
        </div>

        {draft.testResult && (
          <ConnectionTestResult
            testResult={draft.testResult}
            showProjectMetadata={showProjectMetadata}
            integrationName={integration.display_name}
            onRetry={hasCapability("test_connection") ? () => void actions.handleTest() : undefined}
            retrying={actions.testing}
          />
        )}

        <ConnectionOperations
          hasCapability={hasCapability}
          canOperate={canOperate}
          configured={connection.configured}
          saving={actions.saving}
          testing={actions.testing}
          pushing={actions.pushing}
          retrying={actions.retrying}
          disconnecting={actions.disconnecting}
          showPushAction={!hasPreviewPush}
          showRetryAction={!hasPreviewPush}
          onTest={() => void actions.handleTest()}
          onPush={() => void actions.handlePush()}
          onRetry={() => void actions.handleRetry()}
          onDisconnect={() => actions.setConfirmDisconnectOpen(true)}
        />

        <SettingsSaveBar
          dirty={draft.dirty}
          saving={actions.saving}
          onDiscard={draft.resetDraft}
          sticky={false}
          summary={draft.dirty ? "Unsaved connection changes" : "No unsaved changes"}
        />
      </form>

      {renderDetails?.({
        integration,
        connection,
        statusOptions: draft.statusOptions,
        hasCapability,
        draftState: draft,
        canOperate,
        fieldDomId,
      })}

      <ConfirmDialog
        open={actions.confirmProjectOpen}
        onCancel={() => actions.setConfirmProjectOpen(false)}
        onConfirm={() => void actions.handleConfirmProjectChange()}
        title={resolvedCopy.changeTitle(integration.display_name)}
        message={resolvedCopy.changeMessage(integration.display_name)}
        confirmLabel={resolvedCopy.changeConfirmLabel}
        cancelLabel="Cancel"
        variant="danger"
        loading={actions.saving}
      />

      <ConfirmDialog
        open={actions.confirmDisconnectOpen}
        onCancel={() => actions.setConfirmDisconnectOpen(false)}
        onConfirm={() => void actions.handleDisconnect()}
        title={resolvedCopy.disconnectTitle(connection.target_name)}
        message={resolvedCopy.disconnectMessage(integration.display_name, connection.target_name)}
        confirmLabel="Disconnect connection"
        cancelLabel="Cancel"
        variant="danger"
        loading={actions.disconnecting}
      />
    </Card>
  );
}
