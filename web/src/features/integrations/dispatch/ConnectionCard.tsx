import {
  Alert,
  Badge,
  Button,
  Card,
  CheckboxField,
  ConfirmDialog,
  Field,
  Input,
  Select,
  StatusBadge,
  Switch,
} from "@ui";
import { AlertCircle, CheckCircle2, Plug, RefreshCw } from "lucide-react";
import { useEffect, useState } from "react";
import { ApiError } from "../../../api/client";
import type {
  IntegrationConfigField,
  IntegrationConnection,
  IntegrationOut,
  IntegrationTestResponse,
} from "../../../api/integrations";
import { useIntegrationConnectionMutations } from "../../../hooks/useIntegrations";
import { getErrorMessage } from "../../../lib/utils";
import { SettingsAlerts } from "../../settings/SettingsAlerts";
import { SettingsFormActions } from "../../settings/SettingsFormActions";
import { ConnectionStatusBanner, connectionStateLabel } from "./ConnectionStatusBanner";
import {
  buildConnectionConfig,
  buildDraft,
  type ConnectionDraft,
  emptySecretDrafts,
  fieldUsesDraftTestStatuses,
  isConnectionDirty,
  isSecretConfigured,
  type SecretDraftState,
  statusOptionsFromTest,
} from "./connectionDraft";
import { ManagedTasksSection } from "./ManagedTasksSection";

const REVISION_CONFLICT_MESSAGE =
  "This connection changed since it was loaded. Reload to get the latest revision, then review your changes and try again.";

function isConflictCode(err: unknown, code: string): boolean {
  return err instanceof ApiError && err.status === 409 && err.message.includes(code);
}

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
  const mutations = useIntegrationConnectionMutations(integration.id);
  const cardPrefix = `${sanitizeIdPart(integration.id)}-${sanitizeIdPart(connection.target_id)}`;
  const fieldDomId = (key: string) => `${cardPrefix}-${sanitizeIdPart(key)}`;

  const [draft, setDraft] = useState<ConnectionDraft>(() => buildDraft(connection, fields));
  const [baseline, setBaseline] = useState<ConnectionDraft>(() => buildDraft(connection, fields));
  const [secretDrafts, setSecretDrafts] = useState<Record<string, SecretDraftState>>(() =>
    emptySecretDrafts(fields),
  );
  const [enabled, setEnabled] = useState(connection.enabled);
  const [baselineEnabled, setBaselineEnabled] = useState(connection.enabled);
  const [autoPush, setAutoPush] = useState(connection.auto_push);
  const [baselineAutoPush, setBaselineAutoPush] = useState(connection.auto_push);

  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [pushing, setPushing] = useState(false);
  const [retrying, setRetrying] = useState(false);
  const [disconnecting, setDisconnecting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [successMessage, setSuccessMessage] = useState<string | null>(null);
  const [conflict, setConflict] = useState(false);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [testResult, setTestResult] = useState<IntegrationTestResponse | null>(null);
  const [confirmProjectOpen, setConfirmProjectOpen] = useState(false);
  const [confirmDisconnectOpen, setConfirmDisconnectOpen] = useState(false);

  // Reseed from each confirmed server revision (save, reload, disconnect).
  // Connection-only invalidations such as push keep the same revision and do
  // not discard unsaved edits.
  // biome-ignore lint/correctness/useExhaustiveDependencies: fields are metadata for the connection revision
  useEffect(() => {
    const next = buildDraft(connection, fields);
    setDraft(next);
    setBaseline(next);
    setSecretDrafts(emptySecretDrafts(fields));
    setEnabled(connection.enabled);
    setBaselineEnabled(connection.enabled);
    setAutoPush(connection.auto_push);
    setBaselineAutoPush(connection.auto_push);
    setTestResult(null);
    setFieldErrors({});
    setConflict(false);
    setError(null);
  }, [
    connection.revision,
    connection.configured,
    connection.target_id,
    connection.integration_id,
    fields,
  ]);

  const statusOptions = statusOptionsFromTest(testResult);
  const dirty = isConnectionDirty(
    fields,
    draft,
    baseline,
    secretDrafts,
    connection,
    enabled,
    baselineEnabled,
    autoPush,
    baselineAutoPush,
  );
  const canOperate = connection.configured && connection.enabled && connection.token_set;
  const hasCapability = (capability: string) => integration.capabilities.includes(capability);
  const confirmOnChangeFields = fields.filter((field) => field.confirm_on_change && !field.secret);
  const confirmChangeRequired =
    connection.configured &&
    confirmOnChangeFields.some((field) => {
      const baselineValue = baseline[field.key];
      const draftValue = draft[field.key];
      if (draftValue === baselineValue) return false;
      if (field.type === "boolean") {
        return baselineValue !== undefined && draftValue !== baselineValue;
      }
      return typeof baselineValue === "string" && baselineValue !== "";
    });

  const invalidateDraftTestResult = () => {
    setTestResult(null);
  };

  const setDraftField = (key: string, value: string | boolean) => {
    const field = fields.find((candidate) => candidate.key === key);
    // Selecting a value sourced from the draft test (e.g. a resolve status)
    // does not change the connection-defining inputs, so keep the test result
    // and its options. Every other edit invalidates the tested project/status
    // metadata.
    if (!field || !fieldUsesDraftTestStatuses(field)) {
      invalidateDraftTestResult();
    }
    setDraft((prev) => ({ ...prev, [key]: value }));
    setFieldErrors((prev) => {
      if (!(key in prev)) return prev;
      const next = { ...prev };
      delete next[key];
      return next;
    });
    if (!conflict) setError(null);
  };

  const setSecretField = (key: string, value: string) => {
    invalidateDraftTestResult();
    setSecretDrafts((prev) => ({
      ...prev,
      [key]: { value, clear: false },
    }));
    setFieldErrors((prev) => {
      if (!(key in prev)) return prev;
      const next = { ...prev };
      delete next[key];
      return next;
    });
    if (!conflict) setError(null);
  };

  const setSecretClear = (key: string, clear: boolean) => {
    invalidateDraftTestResult();
    setSecretDrafts((prev) => ({
      ...prev,
      [key]: { value: clear ? "" : (prev[key]?.value ?? ""), clear },
    }));
    if (!conflict) setError(null);
  };

  const resetDraft = () => {
    setDraft({ ...baseline });
    setSecretDrafts(emptySecretDrafts(fields));
    setEnabled(baselineEnabled);
    setAutoPush(baselineAutoPush);
    setFieldErrors({});
    setConflict(false);
    setError(null);
    setSuccessMessage(null);
    invalidateDraftTestResult();
  };

  const validateAndBuild = () => {
    const built = buildConnectionConfig(fields, draft, secretDrafts);
    setFieldErrors(built.errors);
    if (Object.keys(built.errors).length > 0) {
      setError("Fix the highlighted fields before continuing.");
      return null;
    }
    return built.config;
  };

  const handleTest = async () => {
    setSuccessMessage(null);
    setConflict(false);
    setError(null);
    invalidateDraftTestResult();
    const config = validateAndBuild();
    if (!config) return;
    setTesting(true);
    try {
      const result = await mutations.test.mutateAsync({
        targetId: connection.target_id,
        config,
      });
      setTestResult(result);
    } catch (err) {
      if (err instanceof ApiError && Object.keys(err.fieldErrors).length > 0) {
        setFieldErrors(err.fieldErrors);
      }
      setError(getErrorMessage(err, "Failed to test connection"));
    } finally {
      setTesting(false);
    }
  };

  const performSave = async (confirmAbandon: boolean) => {
    setSuccessMessage(null);
    setConflict(false);
    setError(null);
    const config = validateAndBuild();
    if (!config) return;
    setSaving(true);
    try {
      const updated = await mutations.save.mutateAsync({
        targetId: connection.target_id,
        body: {
          enabled,
          auto_push: autoPush,
          expected_revision: connection.revision,
          confirm_abandon: confirmAbandon,
          config,
        },
      });
      const next = buildDraft(updated, fields);
      setDraft(next);
      setBaseline(next);
      setSecretDrafts(emptySecretDrafts(fields));
      setEnabled(updated.enabled);
      setBaselineEnabled(updated.enabled);
      setAutoPush(updated.auto_push);
      setBaselineAutoPush(updated.auto_push);
      setTestResult(null);
      setFieldErrors({});
      setSuccessMessage(
        confirmAbandon
          ? "Connection saved. Local managed tasks for the previous project were abandoned."
          : "Connection saved.",
      );
    } catch (err) {
      if (isConflictCode(err, "project_change_requires_confirmation")) {
        setConfirmProjectOpen(true);
        return;
      }
      if (isConflictCode(err, "settings_revision_conflict")) {
        setConflict(true);
        setError(REVISION_CONFLICT_MESSAGE);
        return;
      }
      if (err instanceof ApiError && Object.keys(err.fieldErrors).length > 0) {
        setFieldErrors(err.fieldErrors);
      }
      setError(getErrorMessage(err, "Failed to save connection"));
    } finally {
      setSaving(false);
    }
  };

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    setSuccessMessage(null);
    setConflict(false);
    setError(null);
    if (!validateAndBuild()) return;
    if (confirmChangeRequired) {
      setConfirmProjectOpen(true);
      return;
    }
    await performSave(false);
  };

  const handleConfirmProjectChange = async () => {
    setConfirmProjectOpen(false);
    await performSave(true);
  };

  const handleReload = async () => {
    resetDraft();
    await onReload?.();
  };

  const handlePush = async () => {
    setSuccessMessage(null);
    setConflict(false);
    setError(null);
    setPushing(true);
    try {
      const result = await mutations.push.mutateAsync(connection.target_id);
      setSuccessMessage(`Manual push queued (delivery #${result.delivery_id}).`);
    } catch (err) {
      setError(getErrorMessage(err, "Failed to queue manual push"));
    } finally {
      setPushing(false);
    }
  };

  const handleRetry = async () => {
    setSuccessMessage(null);
    setConflict(false);
    setError(null);
    setRetrying(true);
    try {
      const result = await mutations.retry.mutateAsync(connection.target_id);
      setSuccessMessage(
        result.reset > 0
          ? `Retried ${result.reset} failed deliver${result.reset === 1 ? "y" : "ies"}.`
          : "No failed deliveries to retry.",
      );
    } catch (err) {
      setError(getErrorMessage(err, "Failed to retry deliveries"));
    } finally {
      setRetrying(false);
    }
  };

  const handleDisconnect = async () => {
    setConfirmDisconnectOpen(false);
    setSuccessMessage(null);
    setConflict(false);
    setError(null);
    setDisconnecting(true);
    try {
      await mutations.disconnect.mutateAsync(connection.target_id);
      setTestResult(null);
      setSuccessMessage(
        "Connection disconnected. The stored secret was cleared and local managed tasks were abandoned.",
      );
    } catch (err) {
      setError(getErrorMessage(err, "Failed to disconnect connection"));
    } finally {
      setDisconnecting(false);
    }
  };

  const renderSecretField = (field: IntegrationConfigField) => {
    const id = fieldDomId(field.key);
    const configured = isSecretConfigured(connection, field);
    const secret = secretDrafts[field.key] ?? { value: "", clear: false };
    const willClear = secret.clear && configured;
    const willReplace = secret.value.trim() !== "" && !secret.clear;
    return (
      <div key={field.key} className="space-y-2">
        <Field id={id} label={field.label} hint={field.hint} error={fieldErrors[field.key]}>
          <Input
            id={id}
            type="password"
            autoComplete="new-password"
            value={secret.value}
            onChange={(event) => setSecretField(field.key, event.target.value)}
            placeholder={
              configured
                ? "Leave blank to keep the stored value"
                : (field.placeholder ?? `Enter ${field.label.toLowerCase()}`)
            }
            disabled={saving}
          />
        </Field>
        <div className="flex flex-wrap items-center gap-2 text-xs text-fg-muted">
          <Badge variant={configured ? "success" : "neutral"}>
            {configured ? "Configured" : "Not configured"}
          </Badge>
          {willClear ? (
            <span role="status">Stored value will be cleared on save.</span>
          ) : willReplace ? (
            <span role="status">Saving will replace the stored value.</span>
          ) : configured ? (
            <span>Stored encrypted; the value is never displayed.</span>
          ) : (
            <span>No value stored.</span>
          )}
        </div>
        {configured && (
          <fieldset disabled={saving}>
            <CheckboxField
              id={`${id}-clear`}
              label={`Clear stored ${field.label} on save`}
              checked={secret.clear}
              onChange={(checked) => setSecretClear(field.key, checked)}
            />
          </fieldset>
        )}
      </div>
    );
  };

  const renderField = (field: IntegrationConfigField) => {
    if (field.secret) return renderSecretField(field);
    const id = fieldDomId(field.key);
    const value = draft[field.key];
    const error = fieldErrors[field.key];

    if (field.type === "boolean") {
      return (
        <fieldset key={field.key} disabled={saving} className="space-y-1">
          <CheckboxField
            id={id}
            label={field.label}
            checked={Boolean(value)}
            onChange={(checked) => setDraftField(field.key, checked)}
            hint={field.hint ?? undefined}
          />
          {error && (
            <p id={`${id}-error`} role="alert" className="text-xs text-danger-700">
              {error}
            </p>
          )}
        </fieldset>
      );
    }

    if (fieldUsesDraftTestStatuses(field)) {
      const stringValue = typeof value === "string" ? value : "";
      const hasCurrent = statusOptions.some((option) => String(option.id) === stringValue);
      const statusHint = [
        field.hint,
        statusOptions.length > 0
          ? "Statuses loaded from the draft test."
          : "Run Test connection to load statuses for the selected project.",
      ]
        .filter(Boolean)
        .join(" ");
      return (
        <Field key={field.key} id={id} label={field.label} hint={statusHint} error={error}>
          <Select
            id={id}
            value={stringValue}
            onChange={(event) => setDraftField(field.key, event.target.value)}
            disabled={saving}
          >
            <option value="">Not set (use peer default)</option>
            {statusOptions.map((option) => (
              <option key={option.id} value={String(option.id)}>
                {option.name} ({option.category})
              </option>
            ))}
            {stringValue !== "" && !hasCurrent && (
              <option value={stringValue}>Status #{stringValue}</option>
            )}
          </Select>
        </Field>
      );
    }

    if (field.type === "select") {
      const stringValue = typeof value === "string" ? value : "";
      const options = field.options ?? [];
      return (
        <Field key={field.key} id={id} label={field.label} hint={field.hint} error={error}>
          <Select
            id={id}
            value={stringValue}
            onChange={(event) => setDraftField(field.key, event.target.value)}
            disabled={saving}
          >
            {options.map((option) => (
              <option key={option} value={option}>
                {option}
              </option>
            ))}
            {stringValue !== "" && !options.includes(stringValue) && (
              <option value={stringValue}>{stringValue}</option>
            )}
          </Select>
        </Field>
      );
    }

    if (field.type === "integer" || field.type === "number") {
      return (
        <Field key={field.key} id={id} label={field.label} hint={field.hint} error={error}>
          <Input
            id={id}
            type="number"
            min={field.min ?? undefined}
            max={field.max ?? undefined}
            value={typeof value === "string" ? value : ""}
            onChange={(event) => setDraftField(field.key, event.target.value)}
            placeholder={field.placeholder ?? undefined}
            disabled={saving}
          />
        </Field>
      );
    }

    const inputType =
      field.type === "url" ? "url" : field.type === "password" ? "password" : "text";
    return (
      <Field key={field.key} id={id} label={field.label} hint={field.hint} error={error}>
        <Input
          id={id}
          type={inputType}
          value={typeof value === "string" ? value : ""}
          onChange={(event) => setDraftField(field.key, event.target.value)}
          placeholder={field.placeholder ?? undefined}
          disabled={saving}
        />
      </Field>
    );
  };

  const state = connection.state || "unknown";

  return (
    <Card variant="bordered" padding="lg" className="space-y-6">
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

      <ConnectionStatusBanner connection={connection} integrationName={integration.display_name} />

      <SettingsAlerts
        error={error}
        success={Boolean(successMessage)}
        successMessage={successMessage ?? undefined}
      />

      {conflict && (
        <div>
          <Button
            type="button"
            variant="secondary"
            icon={<RefreshCw size={14} />}
            onClick={() => void handleReload()}
          >
            Reload connection
          </Button>
        </div>
      )}

      <form onSubmit={handleSubmit} className="space-y-6" noValidate>
        <div className="flex flex-wrap gap-x-8 gap-y-3">
          <div className="flex items-center gap-2">
            <Switch
              id={`${cardPrefix}-enabled`}
              checked={enabled}
              onCheckedChange={setEnabled}
              disabled={saving}
              aria-label={`Enable ${integration.display_name} for ${connection.target_name}`}
            />
            <label htmlFor={`${cardPrefix}-enabled`} className="text-sm text-fg">
              Enable connection
            </label>
          </div>
          <div className="flex items-center gap-2">
            <Switch
              id={`${cardPrefix}-auto-push`}
              checked={autoPush}
              onCheckedChange={setAutoPush}
              disabled={saving}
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

        <div className="space-y-5">{fields.map(renderField)}</div>

        {testResult && (
          <Alert
            variant={testResult.ok ? "success" : "error"}
            role={testResult.ok ? "status" : "alert"}
            className="flex gap-2"
          >
            {testResult.ok ? (
              <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
            ) : (
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
            )}
            <div className="space-y-1 text-sm">
              {testResult.ok ? (
                <>
                  <p className="font-medium">Connection test succeeded.</p>
                  <p>
                    Project: {testResult.project_name ?? "Unnamed"}
                    {testResult.project_id != null ? ` (#${testResult.project_id})` : ""}
                  </p>
                  {testResult.resolve_status && (
                    <p>
                      Resolve status: {testResult.resolve_status.name} (
                      {testResult.resolve_status.category})
                    </p>
                  )}
                  <p className="text-xs">Draft values were tested only; nothing was saved.</p>
                </>
              ) : (
                <>
                  <p className="font-medium">Connection test failed.</p>
                  {testResult.error_code && <p>Error code: {testResult.error_code}</p>}
                  {testResult.error_message && <p>{testResult.error_message}</p>}
                </>
              )}
            </div>
          </Alert>
        )}

        <div className="flex flex-wrap items-center gap-3 border-t border-border pt-4">
          {hasCapability("test_connection") && (
            <Button
              type="button"
              variant="secondary"
              icon={<Plug size={14} />}
              onClick={() => void handleTest()}
              disabled={testing || saving}
            >
              {testing ? "Testing…" : "Test connection"}
            </Button>
          )}
          {hasCapability("manual_push") && (
            <Button
              type="button"
              variant="secondary"
              onClick={() => void handlePush()}
              disabled={!canOperate || pushing || saving}
              title={
                canOperate
                  ? "Queue a manual reconcile delivery now"
                  : "Enable the connection and save a token before pushing"
              }
            >
              {pushing ? "Pushing…" : "Push unmatched now"}
            </Button>
          )}
          {(hasCapability("manual_push") || hasCapability("reconcile_after_sync")) && (
            <Button
              type="button"
              variant="secondary"
              icon={<RefreshCw size={14} />}
              onClick={() => void handleRetry()}
              disabled={!canOperate || retrying || saving}
              title={
                canOperate
                  ? "Reset failed deliveries to pending"
                  : "Enable the connection and save a token before retrying"
              }
            >
              {retrying ? "Retrying…" : "Retry"}
            </Button>
          )}
          {connection.configured && (
            <Button
              type="button"
              variant="danger-outline"
              onClick={() => setConfirmDisconnectOpen(true)}
              disabled={disconnecting || saving}
            >
              {disconnecting ? "Disconnecting…" : "Disconnect"}
            </Button>
          )}
        </div>

        <SettingsFormActions
          loading={saving}
          saveLabel="Save Changes"
          dirty={dirty}
          onReset={resetDraft}
        />
      </form>

      {hasCapability("track_tasks") && (
        <div className="border-t border-border pt-4">
          <ManagedTasksSection
            integrationId={integration.id}
            targetId={connection.target_id}
            targetName={connection.target_name}
            configured={connection.configured}
            statuses={statusOptions}
          />
        </div>
      )}

      <ConfirmDialog
        open={confirmProjectOpen}
        onCancel={() => setConfirmProjectOpen(false)}
        onConfirm={() => void handleConfirmProjectChange()}
        title={`Change ${integration.display_name} project?`}
        message={`Changing the project abandons the managed tasks and local pointers recorded for the previous project. ${integration.display_name} tasks themselves are not deleted.`}
        confirmLabel="Change project and save"
        cancelLabel="Cancel"
        variant="danger"
        loading={saving}
      />

      <ConfirmDialog
        open={confirmDisconnectOpen}
        onCancel={() => setConfirmDisconnectOpen(false)}
        onConfirm={() => void handleDisconnect()}
        title={`Disconnect ${connection.target_name}?`}
        message={`Disconnecting clears the stored secret, disables the ${integration.display_name} connection, and abandons local managed-task pointers. ${integration.display_name} tasks themselves are not deleted.`}
        confirmLabel="Disconnect connection"
        cancelLabel="Cancel"
        variant="danger"
        loading={disconnecting}
      />
    </Card>
  );
}
