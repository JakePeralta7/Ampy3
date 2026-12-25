import { Button, Card, ConfirmDialog, SettingsSaveBar, Switch } from "@ui";
import { RefreshCw } from "lucide-react";
import type { IntegrationConnection, IntegrationOut } from "../../../api/integrations";
import { SettingsAlerts } from "../../../components/Settings/SettingsAlerts";
import { useRegisterSettingsDraft } from "../../../components/Settings/SettingsDraftGuard";
import { ConnectionCardHeader } from "../ConnectionCardHeader";
import { ConnectionFields } from "../ConnectionFields";
import { ConnectionOperations } from "../ConnectionOperations";
import { ConnectionTestResult } from "../ConnectionTestResult";
import { isConnectionOperable } from "../connectionDraft";
import { useConnectionActions } from "../useConnectionActions";
import { useConnectionDraft } from "../useConnectionDraft";
import { DISPATCH_CONNECTION_MESSAGES, dispatchConnectionNextStep } from "./connectionPresentation";
import { ManagedTasksSection } from "./ManagedTasksSection";

function sanitizeIdPart(value: string): string {
  return value.replace(/[^a-zA-Z0-9_-]/g, "-").toLowerCase();
}

interface ConnectionCardProps {
  integration: IntegrationOut;
  connection: IntegrationConnection;
  onReload?: () => Promise<unknown>;
}

export function ConnectionCard({ integration, connection, onReload }: ConnectionCardProps) {
  const fields = integration.config_fields;
  const cardPrefix = `${sanitizeIdPart(integration.id)}-${sanitizeIdPart(connection.target_id)}`;
  const fieldDomId = (key: string) => `${cardPrefix}-${sanitizeIdPart(key)}`;

  const draft = useConnectionDraft({ connection, fields });
  const actions = useConnectionActions({
    integrationId: integration.id,
    connection,
    draft,
    onReload,
    messages: DISPATCH_CONNECTION_MESSAGES,
  });

  useRegisterSettingsDraft(
    `connection:${integration.id}:${connection.target_id}`,
    `${integration.display_name} connection`,
    draft.dirty,
    draft.resetDraft,
  );

  const canOperate = isConnectionOperable(connection, fields);
  const hasCapability = (capability: string) => integration.capabilities.includes(capability);

  return (
    <Card variant="bordered" padding="lg" className="space-y-6">
      <ConnectionCardHeader
        integration={integration}
        connection={connection}
        nextStep={dispatchConnectionNextStep}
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
        </div>
        <p className="text-xs text-fg-muted">
          Enable connection turns on deliveries for this target. Auto-push queues a delivery after
          each completed sync when enabled.
        </p>

        <div className="space-y-5">
          <ConnectionFields
            fields={fields}
            connection={connection}
            draft={draft.draft}
            secretDrafts={draft.secretDrafts}
            fieldErrors={draft.fieldErrors}
            statusOptions={draft.statusOptions}
            saving={actions.saving}
            fieldDomId={fieldDomId}
            onDraftFieldChange={draft.setDraftField}
            onSecretFieldChange={draft.setSecretField}
            onSecretClearChange={draft.setSecretClear}
          />
        </div>

        {draft.testResult && (
          <ConnectionTestResult testResult={draft.testResult} showProjectMetadata />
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

      {hasCapability("track_tasks") && (
        <div className="border-t border-border pt-4">
          <ManagedTasksSection
            integrationId={integration.id}
            targetId={connection.target_id}
            targetName={connection.target_name}
            configured={connection.configured}
            statuses={draft.statusOptions}
          />
        </div>
      )}

      <ConfirmDialog
        open={actions.confirmProjectOpen}
        onCancel={() => actions.setConfirmProjectOpen(false)}
        onConfirm={() => void actions.handleConfirmProjectChange()}
        title={`Change ${integration.display_name} project?`}
        message={`Changing the project abandons the managed tasks and local pointers recorded for the previous project. ${integration.display_name} tasks themselves are not deleted.`}
        confirmLabel="Change project and save"
        cancelLabel="Cancel"
        variant="danger"
        loading={actions.saving}
      />

      <ConfirmDialog
        open={actions.confirmDisconnectOpen}
        onCancel={() => actions.setConfirmDisconnectOpen(false)}
        onConfirm={() => void actions.handleDisconnect()}
        title={`Disconnect ${connection.target_name}?`}
        message={`Disconnecting clears the stored secret, disables the ${integration.display_name} connection, and abandons local managed-task pointers. ${integration.display_name} tasks themselves are not deleted.`}
        confirmLabel="Disconnect connection"
        cancelLabel="Cancel"
        variant="danger"
        loading={actions.disconnecting}
      />
    </Card>
  );
}
