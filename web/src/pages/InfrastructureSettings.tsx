import { Alert, Badge, Card, CheckboxField, ErrorSummary, Field, Input, PageLayout } from "@ui";
import { AlertCircle, Loader } from "lucide-react";
import { useState } from "react";
import type { SettingsUpdate } from "../api/settings";
import { RestartNotice } from "../features/settings/RestartNotice";
import { SettingsAlerts } from "../features/settings/SettingsAlerts";
import { SettingsFormActions } from "../features/settings/SettingsFormActions";
import { settingsErrorSummaryItems } from "../features/settings/settingsErrors";
import { useSettingsForm } from "../hooks/useSettingsForm";
import { parsePositiveInt } from "../lib/numbers";

type NumericField =
  | "source_playlist_cache_ttl_seconds"
  | "explore_cache_ttl_seconds"
  | "yt_dlp_timeout"
  | "ytmusic_explore_timeout_seconds"
  | "session_ttl_hours"
  | "sync_run_retention_days"
  | "audit_log_retention_days"
  | "retention_batch_size";

type FormField = "history_retention_enabled" | NumericField;

const INFRA_FIELD_IDS: Record<string, string> = {
  history_retention_enabled: "history-retention-enabled",
  source_playlist_cache_ttl_seconds: "source-playlist-cache-ttl",
  explore_cache_ttl_seconds: "explore-cache-ttl",
  yt_dlp_timeout: "yt-dlp-timeout",
  ytmusic_explore_timeout_seconds: "ytmusic-explore-timeout",
  session_ttl_hours: "session-ttl",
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
  "sync_run_retention_days",
  "audit_log_retention_days",
  "retention_batch_size",
];

const NUMERIC_MAX: Partial<Record<NumericField, number>> = {
  session_ttl_hours: 8760,
  retention_batch_size: 10000,
};

function numericError(field: NumericField): string {
  const max = NUMERIC_MAX[field];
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
    }),
    saveErrorMessage: "Failed to save infrastructure settings",
  });
  const [fieldErrorsLocal, setFieldErrorsLocal] = useState<Partial<Record<NumericField, string>>>(
    {},
  );

  const handleNumberChange = (field: NumericField, raw: string) => {
    const parsed = raw === "" ? "" : Number.parseInt(raw, 10);
    setField(field, Number.isNaN(parsed) ? "" : parsed);
    setFieldErrorsLocal((prev) => ({ ...prev, [field]: undefined }));
  };

  const handleReset = () => {
    reset();
    setFieldErrorsLocal({});
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!values) return;
    setError(null);

    const errors: Partial<Record<NumericField, string>> = {};
    const numbers: Partial<Record<NumericField, number>> = {};
    for (const field of NUMERIC_FIELDS) {
      const parsed = parsePositiveInt(values[field] as number | "", NUMERIC_MAX[field]);
      if (parsed === null) {
        errors[field] = numericError(field);
      } else {
        numbers[field] = parsed;
      }
    }
    setFieldErrorsLocal(errors);
    if (Object.keys(errors).length > 0) return;

    const updateData: SettingsUpdate = {
      source_playlist_cache_ttl_seconds: numbers.source_playlist_cache_ttl_seconds as number,
      explore_cache_ttl_seconds: numbers.explore_cache_ttl_seconds as number,
      yt_dlp_timeout: numbers.yt_dlp_timeout as number,
      ytmusic_explore_timeout_seconds: numbers.ytmusic_explore_timeout_seconds as number,
      session_ttl_hours: numbers.session_ttl_hours as number,
    };

    // Only send retention keys that actually changed. The API reports every
    // restart-required key present in the request, so sending unchanged
    // retention knobs on an unrelated edit would falsely claim a worker
    // restart is needed.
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
    fieldErrorsLocal[field as NumericField] ?? fieldErrors[field];

  const historyRetentionEnabled = Boolean(values.history_retention_enabled);

  const mergedErrors: Record<string, string> = { ...fieldErrors };
  for (const [key, value] of Object.entries(fieldErrorsLocal)) {
    if (value) mergedErrors[key] = value;
  }
  const summaryErrors = settingsErrorSummaryItems(mergedErrors, INFRA_FIELD_IDS);
  if (summaryErrors.length === 0 && error) {
    summaryErrors.push({ message: error });
  }

  return (
    <PageLayout
      title="Infrastructure"
      subtitle="Configure caching, retention, timeouts, and logging"
      maxWidth="md"
    >
      <ErrorSummary errors={summaryErrors} documentTitle="Infrastructure" className="mb-6" />
      <SettingsAlerts error={error} success={success} />
      <RestartNotice keys={restartRequired} className="mb-6" />

      <form onSubmit={handleSubmit} className="space-y-6" noValidate>
        <Card>
          <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
            <div>
              <h3 className="text-section-title text-fg">Retention</h3>
              <p className="mt-1 text-xs text-fg-muted">
                Daily cleanup of old sync runs and audit history. The API/scheduler process applies
                these values immediately; Celery workers read them at startup.
              </p>
            </div>
            <Badge variant="warning">Worker restart required</Badge>
          </div>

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
        </Card>

        <Card>
          <h3 className="mb-4 text-section-title text-fg">Caching &amp; Timeouts</h3>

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
        </Card>

        <Card>
          <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
            <h3 className="text-section-title text-fg">Deployment-managed Settings</h3>
            <Badge variant="neutral">Read-only</Badge>
          </div>
          <div className="mb-4 space-y-2">
            <p className="text-sm text-fg-muted">
              Celery broker, worker concurrency, database pool timeouts, log level, and log format
              are bootstrap environment settings. Set them on the containers (
              <code>CELERY_BROKER_URL</code>, <code>CELERY_WORKER_CONCURRENCY</code>,{" "}
              <code>CELERY_LOG_LEVEL</code>, <code>LOG_FORMAT</code>) and recreate the containers to
              apply changes.
            </p>
            <Alert variant="warning">
              <div className="flex gap-2">
                <AlertCircle className="mt-0.5 h-5 w-5 shrink-0" aria-hidden="true" />
                <p className="text-sm">
                  These values are read at process startup and cannot be edited in the Settings UI.
                </p>
              </div>
            </Alert>
          </div>
          <dl className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <div>
              <dt className="text-xs font-medium uppercase tracking-wide text-fg-muted">
                Celery Log Level
              </dt>
              <dd className="mt-1 text-sm text-fg">
                <code>{settings?.celery_log_level ?? "—"}</code>
              </dd>
            </div>
            <div>
              <dt className="text-xs font-medium uppercase tracking-wide text-fg-muted">
                Log Format
              </dt>
              <dd className="mt-1 text-sm text-fg">
                <code>{settings?.log_format ?? "—"}</code>
              </dd>
            </div>
          </dl>
        </Card>

        <div className="border-t border-border pt-4">
          <SettingsFormActions
            loading={saving}
            saveLabel="Save Changes"
            dirty={isDirty}
            onReset={handleReset}
          />
        </div>
      </form>
    </PageLayout>
  );
}
