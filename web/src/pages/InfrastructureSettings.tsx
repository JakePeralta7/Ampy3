import { Alert, Card, Field, FormActions, Input, PageLayout, Select } from "@ui";
import { AlertCircle, CheckCircle2, Loader } from "lucide-react";
import { useEffect, useState } from "react";
import { type AppSettings, type SettingsUpdate, settingsAPI } from "../api/settings";
import { parsePositiveInt } from "../lib/numbers";
import { getErrorMessage } from "../lib/utils";

type NumericField =
  | "source_playlist_cache_ttl_seconds"
  | "explore_cache_ttl_seconds"
  | "yt_dlp_timeout"
  | "session_ttl_hours";

type FormState = {
  celery_log_level: string;
  log_format: string;
} & Record<NumericField, number | "">;

const NUMERIC_FIELDS: NumericField[] = [
  "source_playlist_cache_ttl_seconds",
  "explore_cache_ttl_seconds",
  "yt_dlp_timeout",
  "session_ttl_hours",
];

export function InfrastructureSettingsPage() {
  const [_settings, setSettings] = useState<AppSettings | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState(false);
  const [fieldErrors, setFieldErrors] = useState<Partial<Record<NumericField, string>>>({});

  const [formData, setFormData] = useState<FormState>({
    celery_log_level: "info",
    log_format: "json",
    source_playlist_cache_ttl_seconds: 300,
    explore_cache_ttl_seconds: 900,
    yt_dlp_timeout: 60,
    session_ttl_hours: 24,
  });

  useEffect(() => {
    const loadSettings = async () => {
      try {
        const data = await settingsAPI.getSettings();
        setSettings(data);
        setFormData({
          celery_log_level: data.celery_log_level,
          log_format: data.log_format,
          source_playlist_cache_ttl_seconds: data.source_playlist_cache_ttl_seconds,
          explore_cache_ttl_seconds: data.explore_cache_ttl_seconds,
          yt_dlp_timeout: data.yt_dlp_timeout,
          session_ttl_hours: data.session_ttl_hours,
        });
      } catch (err) {
        setError(getErrorMessage(err));
      } finally {
        setLoading(false);
      }
    };

    loadSettings();
  }, []);

  const handleSelectChange = (field: "celery_log_level" | "log_format", value: string) => {
    setFormData((prev) => ({ ...prev, [field]: value }));
  };

  const handleNumberChange = (field: NumericField, raw: string) => {
    const parsed = raw === "" ? "" : Number.parseInt(raw, 10);
    setFormData((prev) => ({ ...prev, [field]: Number.isNaN(parsed) ? "" : parsed }));
    setFieldErrors((prev) => ({ ...prev, [field]: undefined }));
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setSuccess(false);

    const errors: Partial<Record<NumericField, string>> = {};
    const values: Partial<Record<NumericField, number>> = {};
    for (const field of NUMERIC_FIELDS) {
      const parsed = parsePositiveInt(
        formData[field],
        field === "session_ttl_hours" ? 8760 : undefined,
      );
      if (parsed === null) {
        errors[field] =
          field === "session_ttl_hours"
            ? "Enter a whole number between 1 and 8760"
            : "Enter a whole number of at least 1";
      } else {
        values[field] = parsed;
      }
    }
    setFieldErrors(errors);
    if (Object.keys(errors).length > 0) return;

    setSaving(true);
    try {
      const updateData: SettingsUpdate = {
        celery_log_level: formData.celery_log_level,
        log_format: formData.log_format,
        source_playlist_cache_ttl_seconds: values.source_playlist_cache_ttl_seconds as number,
        explore_cache_ttl_seconds: values.explore_cache_ttl_seconds as number,
        yt_dlp_timeout: values.yt_dlp_timeout as number,
        session_ttl_hours: values.session_ttl_hours as number,
      };

      await settingsAPI.updateSettings(updateData);
      setSuccess(true);
      setTimeout(() => setSuccess(false), 3000);
    } catch (err) {
      setError(getErrorMessage(err));
    } finally {
      setSaving(false);
    }
  };

  if (loading) {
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
      {error && (
        <Alert variant="error" className="mb-6 flex gap-3">
          <AlertCircle className="mt-0.5 h-5 w-5 shrink-0" />
          <p className="text-sm">{error}</p>
        </Alert>
      )}

      {success && (
        <Alert variant="success" className="mb-6 flex gap-3">
          <CheckCircle2 className="mt-0.5 h-5 w-5 shrink-0" />
          <p className="text-sm">Settings saved successfully</p>
        </Alert>
      )}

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
              value={formData.celery_log_level}
              onChange={(e) => handleSelectChange("celery_log_level", e.target.value)}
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
              value={formData.log_format}
              onChange={(e) => handleSelectChange("log_format", e.target.value)}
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
              value={formData.source_playlist_cache_ttl_seconds}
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
              value={formData.explore_cache_ttl_seconds}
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
              value={formData.yt_dlp_timeout}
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
              value={formData.session_ttl_hours}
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
