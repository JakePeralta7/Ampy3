import { Alert, Card, Field, FormActions, Input, Select } from "@ui";
import { AlertCircle, CheckCircle2, Loader } from "lucide-react";
import { useEffect, useState } from "react";
import { type AppSettings, type SettingsUpdate, settingsAPI } from "../api/settings";
import { getErrorMessage } from "../lib/utils";

export function InfrastructureSettingsPage() {
  const [_settings, setSettings] = useState<AppSettings | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState(false);

  const [formData, setFormData] = useState({
    celery_broker_url: "",
    celery_worker_concurrency: 1,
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
          celery_broker_url: data.celery_broker_url,
          celery_worker_concurrency: data.celery_worker_concurrency,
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

  const handleInputChange = (field: keyof typeof formData, value: string | number) => {
    setFormData((prev) => ({
      ...prev,
      [field]: value,
    }));
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setSuccess(false);
    setSaving(true);

    try {
      const updateData: SettingsUpdate = {
        celery_broker_url: formData.celery_broker_url,
        celery_worker_concurrency: formData.celery_worker_concurrency,
        celery_log_level: formData.celery_log_level,
        log_format: formData.log_format,
        source_playlist_cache_ttl_seconds: formData.source_playlist_cache_ttl_seconds,
        explore_cache_ttl_seconds: formData.explore_cache_ttl_seconds,
        yt_dlp_timeout: formData.yt_dlp_timeout,
        session_ttl_hours: formData.session_ttl_hours,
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
      <div className="flex items-center justify-center h-full">
        <Loader className="h-6 w-6 animate-spin text-fg-muted" />
      </div>
    );
  }

  return (
    <div className="flex-1 overflow-auto">
      <div className="max-w-3xl mx-auto px-8 py-6">
        <div className="mb-8">
          <h2 className="text-2xl font-bold text-fg">Infrastructure</h2>
          <p className="text-fg-muted mt-1">Configure Celery workers, caching, and logging</p>
        </div>

        {error && (
          <Alert variant="error" className="mb-6 flex gap-3">
            <AlertCircle className="h-5 w-5 shrink-0 mt-0.5" />
            <p className="text-sm">{error}</p>
          </Alert>
        )}

        {success && (
          <Alert variant="success" className="mb-6 flex gap-3">
            <CheckCircle2 className="h-5 w-5 shrink-0 mt-0.5" />
            <p className="text-sm">Settings saved successfully</p>
          </Alert>
        )}

        <Card>
          <form onSubmit={handleSubmit} className="space-y-6">
            <Field
              id="celery-broker-url"
              label="Celery Broker URL"
              hint="Redis/Valkey connection string for Celery tasks"
            >
              <Input
                id="celery-broker-url"
                type="text"
                value={formData.celery_broker_url}
                onChange={(e) => handleInputChange("celery_broker_url", e.target.value)}
                placeholder="redis://valkey:6379/0"
                disabled={saving}
              />
            </Field>

            <Field
              id="celery-worker-concurrency"
              label="Worker Concurrency"
              hint="Number of concurrent workers"
            >
              <Input
                id="celery-worker-concurrency"
                type="number"
                min="1"
                max="100"
                value={formData.celery_worker_concurrency}
                onChange={(e) =>
                  handleInputChange("celery_worker_concurrency", parseInt(e.target.value, 10))
                }
                disabled={saving}
              />
            </Field>

            <Field
              id="celery-log-level"
              label="Celery Log Level"
              hint="Minimum log level for Celery workers"
            >
              <Select
                value={formData.celery_log_level}
                onChange={(e) => handleInputChange("celery_log_level", e.target.value)}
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
                onChange={(e) => handleInputChange("log_format", e.target.value)}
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
            >
              <Input
                id="source-playlist-cache-ttl"
                type="number"
                min="1"
                value={formData.source_playlist_cache_ttl_seconds}
                onChange={(e) =>
                  handleInputChange(
                    "source_playlist_cache_ttl_seconds",
                    parseInt(e.target.value, 10),
                  )
                }
                disabled={saving}
              />
            </Field>

            <Field
              id="explore-cache-ttl"
              label="Explore Cache TTL"
              hint="Cache duration for Explore content in seconds"
            >
              <Input
                id="explore-cache-ttl"
                type="number"
                min="1"
                value={formData.explore_cache_ttl_seconds}
                onChange={(e) =>
                  handleInputChange("explore_cache_ttl_seconds", parseInt(e.target.value, 10))
                }
                disabled={saving}
              />
            </Field>

            <Field
              id="yt-dlp-timeout"
              label="YT-DLP Timeout"
              hint="Maximum time (in seconds) for YouTube metadata operations"
            >
              <Input
                id="yt-dlp-timeout"
                type="number"
                min="1"
                value={formData.yt_dlp_timeout}
                onChange={(e) => handleInputChange("yt_dlp_timeout", parseInt(e.target.value, 10))}
                disabled={saving}
              />
            </Field>

            <Field id="session-ttl" label="Session TTL" hint="User session timeout in hours">
              <Input
                id="session-ttl"
                type="number"
                min="1"
                value={formData.session_ttl_hours}
                onChange={(e) =>
                  handleInputChange("session_ttl_hours", parseInt(e.target.value, 10))
                }
                disabled={saving}
              />
            </Field>

            <div className="pt-4 border-t border-border">
              <FormActions loading={saving} saveLabel="Save Changes" />
            </div>
          </form>
        </Card>
      </div>
    </div>
  );
}
