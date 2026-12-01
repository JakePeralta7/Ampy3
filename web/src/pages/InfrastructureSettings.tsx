import { Alert, Card, Field, FormActions, Input, PageLayout, Select } from "@ui";
import { AlertCircle, Loader } from "lucide-react";
import { useState } from "react";
import type { SettingsUpdate } from "../api/settings";
import { SettingsAlerts } from "../features/settings/SettingsAlerts";
import { useSettingsForm } from "../hooks/useSettingsForm";
import { parsePositiveInt } from "../lib/numbers";

type NumericField =
  | "source_playlist_cache_ttl_seconds"
  | "explore_cache_ttl_seconds"
  | "yt_dlp_timeout"
  | "session_ttl_hours";

type FormField = "celery_log_level" | "log_format" | NumericField;

const NUMERIC_FIELDS: NumericField[] = [
  "source_playlist_cache_ttl_seconds",
  "explore_cache_ttl_seconds",
  "yt_dlp_timeout",
  "session_ttl_hours",
];

export function InfrastructureSettingsPage() {
  const { values, loading, saving, error, success, setField, save } = useSettingsForm<FormField>({
    pick: (data) => ({
      celery_log_level: data.celery_log_level,
      log_format: data.log_format,
      source_playlist_cache_ttl_seconds: data.source_playlist_cache_ttl_seconds,
      explore_cache_ttl_seconds: data.explore_cache_ttl_seconds,
      yt_dlp_timeout: data.yt_dlp_timeout,
      session_ttl_hours: data.session_ttl_hours,
    }),
    saveErrorMessage: "Failed to save infrastructure settings",
  });
  const [fieldErrors, setFieldErrors] = useState<Partial<Record<NumericField, string>>>({});

  const handleNumberChange = (field: NumericField, raw: string) => {
    const parsed = raw === "" ? "" : Number.parseInt(raw, 10);
    setField(field, Number.isNaN(parsed) ? "" : parsed);
    setFieldErrors((prev) => ({ ...prev, [field]: undefined }));
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!values) return;

    const errors: Partial<Record<NumericField, string>> = {};
    const numbers: Partial<Record<NumericField, number>> = {};
    for (const field of NUMERIC_FIELDS) {
      const parsed = parsePositiveInt(
        values[field] as number | "",
        field === "session_ttl_hours" ? 8760 : undefined,
      );
      if (parsed === null) {
        errors[field] =
          field === "session_ttl_hours"
            ? "Enter a whole number between 1 and 8760"
            : "Enter a whole number of at least 1";
      } else {
        numbers[field] = parsed;
      }
    }
    setFieldErrors(errors);
    if (Object.keys(errors).length > 0) return;

    const updateData: SettingsUpdate = {
      celery_log_level: String(values.celery_log_level),
      log_format: String(values.log_format),
      source_playlist_cache_ttl_seconds: numbers.source_playlist_cache_ttl_seconds as number,
      explore_cache_ttl_seconds: numbers.explore_cache_ttl_seconds as number,
      yt_dlp_timeout: numbers.yt_dlp_timeout as number,
      session_ttl_hours: numbers.session_ttl_hours as number,
    };

    await save(() => updateData);
  };

  if (loading || !values) {
    return (
      <div className="flex h-full items-center justify-center">
        <Loader className="h-6 w-6 animate-spin text-fg-muted" />
      </div>
    );
  }

  return (
    <PageLayout
      title="Infrastructure"
      subtitle="Configure Celery workers, caching, and logging"
      maxWidth="md"
    >
      <SettingsAlerts error={error} success={success} />

      <Card>
        <form onSubmit={handleSubmit} className="space-y-6">
          <Alert variant="warning">
            <AlertCircle className="mt-0.5 h-5 w-5 shrink-0" />
            <p className="text-sm">
              Broker URL and worker concurrency are deployment settings. Set{" "}
              <code>CELERY_BROKER_URL</code> and <code>CELERY_WORKER_CONCURRENCY</code> on the
              containers and restart them to apply changes.
            </p>
          </Alert>

          <Field
            id="celery-log-level"
            label="Celery Log Level"
            hint="Minimum log level for Celery workers"
          >
            <Select
              value={String(values.celery_log_level)}
              onChange={(e) => setField("celery_log_level", e.target.value)}
              disabled={saving}
            >
              <option value="debug">Debug</option>
              <option value="info">Info</option>
              <option value="warning">Warning</option>
              <option value="error">Error</option>
              <option value="critical">Critical</option>
            </Select>
          </Field>

          <Field id="log-format" label="Log Format" hint="Output format for application logs">
            <Select
              value={String(values.log_format)}
              onChange={(e) => setField("log_format", e.target.value)}
              disabled={saving}
            >
              <option value="json">JSON (structured)</option>
              <option value="console">Console (human-readable)</option>
            </Select>
          </Field>

          <Field
            id="source-playlist-cache-ttl"
            label="Source Playlist Cache TTL"
            hint="Cache duration for source playlists in seconds"
            error={fieldErrors.source_playlist_cache_ttl_seconds}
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
            error={fieldErrors.explore_cache_ttl_seconds}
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
            error={fieldErrors.yt_dlp_timeout}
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
            id="session-ttl"
            label="Session TTL"
            hint="User session timeout in hours (1–8760)"
            error={fieldErrors.session_ttl_hours}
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

          <div className="border-t border-border pt-4">
            <FormActions loading={saving} saveLabel="Save Changes" />
          </div>
        </form>
      </Card>
    </PageLayout>
  );
}
