import {
  Alert,
  Badge,
  Card,
  CheckboxField,
  Field,
  fieldErrorsToSummaryItems,
  Input,
  Select,
  SettingsSaveBar,
} from "@ui";
import { AlertCircle, Loader } from "lucide-react";
import { useState } from "react";
import type { SettingsUpdate } from "../api/settings";
import { SettingsAlerts } from "../components/Settings/SettingsAlerts";
import { useRegisterSettingsDraft } from "../components/Settings/SettingsDraftGuard";
import { SettingsErrorSummary } from "../components/Settings/SettingsErrorSummary";
import { SettingsGroupSection } from "../components/Settings/SettingsGroupSection";
import { SettingsPageLayout } from "../components/Settings/SettingsPageLayout";
import {
  INFRASTRUCTURE_FIELD_ORDER,
  INFRASTRUCTURE_GROUPS,
  isSettingsConditionActive,
} from "../components/Settings/settingsGroups";
import { RestartNotice } from "../features/settings/RestartNotice";
import { useHashTarget } from "../hooks/useHashTarget";
import { useSettingsForm } from "../hooks/useSettingsForm";
import { parsePositiveInt } from "../lib/numbers";

type NumericField =
  | "source_playlist_cache_ttl_seconds"
  | "explore_cache_ttl_seconds"
  | "yt_dlp_timeout"
  | "ytmusic_explore_timeout_seconds"
  | "session_ttl_hours"
  | "max_bulk_operations"
  | "celery_worker_concurrency"
  | "db_pool_timeout_seconds"
  | "db_statement_timeout_ms"
  | "sync_run_retention_days"
  | "audit_log_retention_days"
  | "retention_batch_size";

type SelectField = "celery_log_level" | "log_format";

type FormField = "history_retention_enabled" | NumericField | SelectField;

const INFRA_FIELD_IDS: Record<string, string> = {
  history_retention_enabled: "history-retention-enabled",
  source_playlist_cache_ttl_seconds: "source-playlist-cache-ttl",
  explore_cache_ttl_seconds: "explore-cache-ttl",
  yt_dlp_timeout: "yt-dlp-timeout",
  ytmusic_explore_timeout_seconds: "ytmusic-explore-timeout",
  session_ttl_hours: "session-ttl",
  max_bulk_operations: "max-bulk-operations",
  celery_log_level: "celery-log-level",
  log_format: "log-format",
  celery_worker_concurrency: "celery-worker-concurrency",
  db_pool_timeout_seconds: "db-pool-timeout-seconds",
  db_statement_timeout_ms: "db-statement-timeout-ms",
  sync_run_retention_days: "sync-run-retention-days",
  audit_log_retention_days: "audit-log-retention-days",
  retention_batch_size: "retention-batch-size",
};

const NUMERIC_FIELDS: NumericField[] = [
  "source_playlist_cache_ttl_seconds",
  "explore_cache_ttl_seconds",
  "yt_dlp_timeout",
  "ytmusic_explore_timeout_seconds",
  "session_ttl_hours",
  "max_bulk_operations",
  "celery_worker_concurrency",
  "db_pool_timeout_seconds",
  "db_statement_timeout_ms",
  "sync_run_retention_days",
  "audit_log_retention_days",
  "retention_batch_size",
];

const NUMERIC_MAX: Partial<Record<NumericField, number>> = {
  session_ttl_hours: 8760,
  retention_batch_size: 10000,
  max_bulk_operations: 1000,
};

const ZERO_ALLOWED_FIELDS = new Set<NumericField>(["db_statement_timeout_ms"]);

const LOG_LEVEL_OPTIONS = [
  { value: "debug", label: "debug" },
  { value: "info", label: "info" },
  { value: "warning", label: "warning" },
  { value: "error", label: "error" },
  { value: "critical", label: "critical" },
];

const LOG_FORMAT_OPTIONS = [
  { value: "json", label: "json" },
  { value: "console", label: "console" },
];

function parseIntegerField(field: NumericField, value: number | ""): number | null {
  if (ZERO_ALLOWED_FIELDS.has(field)) {
    if (value === "" || !Number.isInteger(value) || value < 0) return null;
    const max = NUMERIC_MAX[field];
    if (max !== undefined && value > max) return null;
    return value;
  }
  return parsePositiveInt(value, NUMERIC_MAX[field]);
}

function numericError(field: NumericField): string {
  const max = NUMERIC_MAX[field];
  if (ZERO_ALLOWED_FIELDS.has(field)) {
    return "Enter a whole number of at least 0";
  }
  if (max !== undefined) {
    return `Enter a whole number between 1 and ${max}`;
  }
  return "Enter a whole number of at least 1";
}

export function InfrastructureSettingsPage() {
  const {
    values,
    settings,
    loading,
    saving,
    error,
    fieldErrors = {},
    isDirty = false,
    dirtyFields = [],
    restartRequired = [],
    success,
    setField,
    reset = () => {},
    save,
    setError = () => {},
  } = useSettingsForm<FormField>({
    pick: (data) => ({
      history_retention_enabled: Boolean(data.history_retention_enabled),
      sync_run_retention_days: data.sync_run_retention_days,
      audit_log_retention_days: data.audit_log_retention_days,
      retention_batch_size: data.retention_batch_size,
      source_playlist_cache_ttl_seconds: data.source_playlist_cache_ttl_seconds,
      explore_cache_ttl_seconds: data.explore_cache_ttl_seconds,
      yt_dlp_timeout: data.yt_dlp_timeout,
      ytmusic_explore_timeout_seconds: data.ytmusic_explore_timeout_seconds,
      session_ttl_hours: data.session_ttl_hours,
      max_bulk_operations: data.max_bulk_operations ?? 100,
      celery_log_level: data.celery_log_level ?? "info",
      log_format: data.log_format ?? "json",
      celery_worker_concurrency: data.celery_worker_concurrency ?? 1,
      db_pool_timeout_seconds: data.db_pool_timeout_seconds ?? 30,
      db_statement_timeout_ms: data.db_statement_timeout_ms ?? 60000,
    }),
    saveErrorMessage: "Failed to save infrastructure settings",
  });
  const [fieldErrorsLocal, setFieldErrorsLocal] = useState<Partial<Record<FormField, string>>>({});
  const hashTarget = useHashTarget();

  const handleNumberChange = (field: NumericField, raw: string) => {
    const parsed = raw === "" ? "" : Number.parseInt(raw, 10);
    setField(field, Number.isNaN(parsed) ? "" : parsed);
    setFieldErrorsLocal((prev) => ({ ...prev, [field]: undefined }));
  };

  const handleReset = () => {
    reset();
    setFieldErrorsLocal({});
  };

  useRegisterSettingsDraft("infrastructure", "Infrastructure settings", isDirty, handleReset);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!values) return;
    setError(null);

    const errors: Partial<Record<FormField, string>> = {};
    const numbers: Partial<Record<NumericField, number>> = {};
    for (const field of NUMERIC_FIELDS) {
      const parsed = parseIntegerField(field, values[field] as number | "");
      if (parsed === null) {
        errors[field] = numericError(field);
      } else {
        numbers[field] = parsed;
      }
    }
    const celeryLogLevel = String(values.celery_log_level ?? "");
    const logFormat = String(values.log_format ?? "");
    if (!LOG_LEVEL_OPTIONS.some((option) => option.value === celeryLogLevel)) {
      errors.celery_log_level = "Select a supported log level";
    }
    if (!LOG_FORMAT_OPTIONS.some((option) => option.value === logFormat)) {
      errors.log_format = "Select a supported log format";
    }
    setFieldErrorsLocal(errors);
    if (Object.keys(errors).length > 0) return;

    const updateData: SettingsUpdate = {
      source_playlist_cache_ttl_seconds: numbers.source_playlist_cache_ttl_seconds as number,
      explore_cache_ttl_seconds: numbers.explore_cache_ttl_seconds as number,
      yt_dlp_timeout: numbers.yt_dlp_timeout as number,
      ytmusic_explore_timeout_seconds: numbers.ytmusic_explore_timeout_seconds as number,
      session_ttl_hours: numbers.session_ttl_hours as number,
      max_bulk_operations: numbers.max_bulk_operations as number,
    };

    // Only send retention/startup-bound keys that actually changed. The API
    // reports every restart-required key present in the request, so sending
    // unchanged keys on an unrelated edit would falsely claim a restart is
    // needed.
    const retentionChanged =
      !settings ||
      Boolean(values.history_retention_enabled) !== Boolean(settings.history_retention_enabled) ||
      numbers.sync_run_retention_days !== settings.sync_run_retention_days ||
      numbers.audit_log_retention_days !== settings.audit_log_retention_days ||
      numbers.retention_batch_size !== settings.retention_batch_size;

    if (retentionChanged) {
      if (
        !settings ||
        Boolean(values.history_retention_enabled) !== Boolean(settings.history_retention_enabled)
      ) {
        updateData.history_retention_enabled = Boolean(values.history_retention_enabled);
      }
      if (!settings || numbers.sync_run_retention_days !== settings.sync_run_retention_days) {
        updateData.sync_run_retention_days = numbers.sync_run_retention_days as number;
      }
      if (!settings || numbers.audit_log_retention_days !== settings.audit_log_retention_days) {
        updateData.audit_log_retention_days = numbers.audit_log_retention_days as number;
      }
      if (!settings || numbers.retention_batch_size !== settings.retention_batch_size) {
        updateData.retention_batch_size = numbers.retention_batch_size as number;
      }
    }

    if (!settings || celeryLogLevel !== settings.celery_log_level) {
      // Validated against LOG_LEVEL_OPTIONS above; the generated union is narrower.
      updateData.celery_log_level = celeryLogLevel as SettingsUpdate["celery_log_level"];
    }
    if (!settings || logFormat !== settings.log_format) {
      updateData.log_format = logFormat as SettingsUpdate["log_format"];
    }
    if (!settings || numbers.celery_worker_concurrency !== settings.celery_worker_concurrency) {
      updateData.celery_worker_concurrency = numbers.celery_worker_concurrency as number;
    }
    if (!settings || numbers.db_pool_timeout_seconds !== settings.db_pool_timeout_seconds) {
      updateData.db_pool_timeout_seconds = numbers.db_pool_timeout_seconds as number;
    }
    if (!settings || numbers.db_statement_timeout_ms !== settings.db_statement_timeout_ms) {
      updateData.db_statement_timeout_ms = numbers.db_statement_timeout_ms as number;
    }

    await save(() => updateData);
  };

  if (loading || !values) {
    return (
      <div className="flex h-full items-center justify-center">
        <Loader className="h-6 w-6 animate-spin text-fg-muted" />
      </div>
    );
  }

  const errorFor = (field: FormField): string | undefined =>
    fieldErrorsLocal[field] ?? fieldErrors[field];

  const historyRetentionEnabled = Boolean(values.history_retention_enabled);

  const mergedErrors: Record<string, string> = { ...fieldErrors };
  for (const [key, value] of Object.entries(fieldErrorsLocal)) {
    if (value) mergedErrors[key] = value;
  }
  const summaryErrors = fieldErrorsToSummaryItems(mergedErrors, {
    order: INFRASTRUCTURE_FIELD_ORDER,
    fieldIdByName: INFRA_FIELD_IDS,
  });
  if (summaryErrors.length === 0 && error) {
    summaryErrors.push({ message: error });
  }

  const groupState = (group: (typeof INFRASTRUCTURE_GROUPS)[number]) => ({
    dirtyFields,
    errors: mergedErrors,
    restartRequired,
    hashTarget,
    conditionActive: isSettingsConditionActive(group, values),
  });
  const [retentionGroup, cachingGroup, timeoutsGroup, loggingGroup, workerGroup] =
    INFRASTRUCTURE_GROUPS;

  return (
    <SettingsPageLayout
      title="Infrastructure"
      subtitle="Configure caching, retention, timeouts, logging, concurrency, and limits"
      maxWidth="md"
    >
      <SettingsErrorSummary
        errors={summaryErrors}
        documentTitle="Infrastructure"
        className="mb-6"
      />
      <SettingsAlerts error={error} success={success} />
      <RestartNotice keys={restartRequired} className="mb-6" />

      <form onSubmit={handleSubmit} className="space-y-6 pb-20" noValidate>
        <SettingsGroupSection
          group={retentionGroup}
          stateInput={groupState(retentionGroup)}
          badges={<Badge variant="warning">Worker restart required</Badge>}
        >
          <div className="space-y-4">
            <fieldset disabled={saving}>
              <CheckboxField
                id="history-retention-enabled"
                label="Enable history retention sweep"
                checked={historyRetentionEnabled}
                onChange={(checked) => setField("history_retention_enabled", checked)}
                hint="When disabled, old sync-run history and audit rows are kept indefinitely."
              />
              {errorFor("history_retention_enabled") && (
                <p
                  id="history-retention-enabled-error"
                  role="alert"
                  className="mt-1 text-xs text-danger-700"
                >
                  {errorFor("history_retention_enabled")}
                </p>
              )}
            </fieldset>

            <Field
              id="sync-run-retention-days"
              label="Sync Run Retention (days)"
              hint="Delete terminal sync runs older than this many days (newest per sync/target always kept)."
              error={errorFor("sync_run_retention_days")}
            >
              <Input
                id="sync-run-retention-days"
                type="number"
                min="1"
                value={String(values.sync_run_retention_days ?? "")}
                onChange={(e) => handleNumberChange("sync_run_retention_days", e.target.value)}
                disabled={saving}
              />
            </Field>

            <Field
              id="audit-log-retention-days"
              label="Audit Log Retention (days)"
              hint="Delete audit log rows older than this many days."
              error={errorFor("audit_log_retention_days")}
            >
              <Input
                id="audit-log-retention-days"
                type="number"
                min="1"
                value={String(values.audit_log_retention_days ?? "")}
                onChange={(e) => handleNumberChange("audit_log_retention_days", e.target.value)}
                disabled={saving}
              />
            </Field>

            <Field
              id="retention-batch-size"
              label="Retention Batch Size"
              hint="Rows deleted per committed batch (1–10000)."
              error={errorFor("retention_batch_size")}
            >
              <Input
                id="retention-batch-size"
                type="number"
                min="1"
                max="10000"
                value={String(values.retention_batch_size ?? "")}
                onChange={(e) => handleNumberChange("retention_batch_size", e.target.value)}
                disabled={saving}
              />
            </Field>

            <p className="text-xs text-fg-muted">
              Changes are saved immediately. Restart the Celery worker for retention sweeps to use
              the new values; the API process applies them without a restart.
            </p>
          </div>
        </SettingsGroupSection>

        <SettingsGroupSection group={cachingGroup} stateInput={groupState(cachingGroup)}>
          <div className="space-y-6">
            <Field
              id="source-playlist-cache-ttl"
              label="Source Playlist Cache TTL"
              hint="Cache duration for source playlists in seconds"
              error={errorFor("source_playlist_cache_ttl_seconds")}
            >
              <Input
                id="source-playlist-cache-ttl"
                type="number"
                min="1"
                value={String(values.source_playlist_cache_ttl_seconds ?? "")}
                onChange={(e) =>
                  handleNumberChange("source_playlist_cache_ttl_seconds", e.target.value)
                }
                disabled={saving}
              />
            </Field>

            <Field
              id="explore-cache-ttl"
              label="Explore Cache TTL"
              hint="Cache duration for Explore content in seconds"
              error={errorFor("explore_cache_ttl_seconds")}
            >
              <Input
                id="explore-cache-ttl"
                type="number"
                min="1"
                value={String(values.explore_cache_ttl_seconds ?? "")}
                onChange={(e) => handleNumberChange("explore_cache_ttl_seconds", e.target.value)}
                disabled={saving}
              />
            </Field>

            <Field
              id="max-bulk-operations"
              label="Bulk Operation Limit"
              hint="Maximum number of schedule IDs accepted per bulk action (1–1000). Applies immediately."
              error={errorFor("max_bulk_operations")}
            >
              <Input
                id="max-bulk-operations"
                type="number"
                min="1"
                max="1000"
                value={String(values.max_bulk_operations ?? "")}
                onChange={(e) => handleNumberChange("max_bulk_operations", e.target.value)}
                disabled={saving}
              />
            </Field>
          </div>
        </SettingsGroupSection>

        <SettingsGroupSection group={timeoutsGroup} stateInput={groupState(timeoutsGroup)}>
          <div className="space-y-6">
            <Field
              id="yt-dlp-timeout"
              label="YT-DLP Timeout"
              hint="Maximum time (in seconds) for YouTube metadata operations"
              error={errorFor("yt_dlp_timeout")}
            >
              <Input
                id="yt-dlp-timeout"
                type="number"
                min="1"
                value={String(values.yt_dlp_timeout ?? "")}
                onChange={(e) => handleNumberChange("yt_dlp_timeout", e.target.value)}
                disabled={saving}
              />
            </Field>

            <Field
              id="ytmusic-explore-timeout"
              label="Explore Timeout"
              hint="Maximum time (in seconds) for interactive Explore requests, separate from the sync timeout"
              error={errorFor("ytmusic_explore_timeout_seconds")}
            >
              <Input
                id="ytmusic-explore-timeout"
                type="number"
                min="1"
                value={String(values.ytmusic_explore_timeout_seconds ?? "")}
                onChange={(e) =>
                  handleNumberChange("ytmusic_explore_timeout_seconds", e.target.value)
                }
                disabled={saving}
              />
            </Field>

            <Field
              id="session-ttl"
              label="Session TTL"
              hint="User session timeout in hours (1–8760)"
              error={errorFor("session_ttl_hours")}
            >
              <Input
                id="session-ttl"
                type="number"
                min="1"
                max="8760"
                value={String(values.session_ttl_hours ?? "")}
                onChange={(e) => handleNumberChange("session_ttl_hours", e.target.value)}
                disabled={saving}
              />
            </Field>
          </div>
        </SettingsGroupSection>

        <SettingsGroupSection
          group={loggingGroup}
          stateInput={groupState(loggingGroup)}
          badges={<Badge variant="warning">API and worker restart required</Badge>}
        >
          <div className="space-y-6">
            <Field
              id="celery-log-level"
              label="Log Level"
              hint="Minimum log level for the API and Celery worker (debug, info, warning, error, critical)."
              error={errorFor("celery_log_level")}
            >
              <Select
                id="celery-log-level"
                value={String(values.celery_log_level ?? "info")}
                onChange={(e) => setField("celery_log_level", e.target.value)}
                disabled={saving}
              >
                {LOG_LEVEL_OPTIONS.map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </Select>
            </Field>

            <Field
              id="log-format"
              label="Log Format"
              hint="json emits one structured object per line; console emits human-readable lines for single-node debugging."
              error={errorFor("log_format")}
            >
              <Select
                id="log-format"
                value={String(values.log_format ?? "json")}
                onChange={(e) => setField("log_format", e.target.value)}
                disabled={saving}
              >
                {LOG_FORMAT_OPTIONS.map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </Select>
            </Field>
          </div>
        </SettingsGroupSection>

        <SettingsGroupSection
          group={workerGroup}
          stateInput={groupState(workerGroup)}
          badges={<Badge variant="warning">Restart required</Badge>}
        >
          <div className="space-y-6">
            <Field
              id="celery-worker-concurrency"
              label="Worker Concurrency"
              hint="Celery worker prefork process count (at least 1). Restart the Celery worker to apply."
              error={errorFor("celery_worker_concurrency")}
            >
              <Input
                id="celery-worker-concurrency"
                type="number"
                min="1"
                value={String(values.celery_worker_concurrency ?? "")}
                onChange={(e) => handleNumberChange("celery_worker_concurrency", e.target.value)}
                disabled={saving}
              />
            </Field>

            <Field
              id="db-pool-timeout-seconds"
              label="Database Pool Timeout (seconds)"
              hint="How long a request waits for a free PostgreSQL connection before failing (at least 1). Restart the API and Celery worker to apply."
              error={errorFor("db_pool_timeout_seconds")}
            >
              <Input
                id="db-pool-timeout-seconds"
                type="number"
                min="1"
                value={String(values.db_pool_timeout_seconds ?? "")}
                onChange={(e) => handleNumberChange("db_pool_timeout_seconds", e.target.value)}
                disabled={saving}
              />
            </Field>

            <Field
              id="db-statement-timeout-ms"
              label="Database Statement Timeout (ms)"
              hint="Server-side PostgreSQL statement timeout per connection (0 disables). Restart the API and Celery worker to apply."
              error={errorFor("db_statement_timeout_ms")}
            >
              <Input
                id="db-statement-timeout-ms"
                type="number"
                min="0"
                value={String(values.db_statement_timeout_ms ?? "")}
                onChange={(e) => handleNumberChange("db_statement_timeout_ms", e.target.value)}
                disabled={saving}
              />
            </Field>
          </div>
        </SettingsGroupSection>

        <Card>
          <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
            <h3 className="text-section-title text-fg">Deployment-managed Settings</h3>
            <Badge variant="neutral">Read-only</Badge>
          </div>
          <div className="mb-4 space-y-2">
            <p className="text-sm text-fg-muted">
              Celery broker and result backend URLs are bootstrap environment settings (
              <code>CELERY_BROKER_URL</code>, <code>CELERY_RESULT_BACKEND</code>). They cannot be
              edited in the Settings UI; set them on the containers and recreate them to apply
              changes. Logging, worker concurrency, and database pool timeouts are editable above.
            </p>
            <Alert variant="warning">
              <div className="flex gap-2">
                <AlertCircle className="mt-0.5 h-5 w-5 shrink-0" aria-hidden="true" />
                <p className="text-sm">
                  Bootstrap values are read at process startup and cannot be edited in the Settings
                  UI.
                </p>
              </div>
            </Alert>
          </div>
        </Card>

        <SettingsSaveBar
          dirty={isDirty}
          saving={saving}
          onDiscard={handleReset}
          summary={isDirty ? "Unsaved infrastructure changes" : "No unsaved changes"}
        />
      </form>
    </SettingsPageLayout>
  );
}
