import { Alert, Card, Field, FormActions, Input } from "@ui";
import { AlertCircle, CheckCircle2, Database, Loader } from "lucide-react";
import { useEffect, useState } from "react";
import { type AppSettings, type SettingsUpdate, settingsAPI } from "../api/settings";
import { getErrorMessage } from "../lib/utils";

export function ServerSettingsPage() {
  const [_settings, setSettings] = useState<AppSettings | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState(false);

  const [formData, setFormData] = useState({
    app_url: "",
    plex_client_id: "",
  });

  useEffect(() => {
    const loadSettings = async () => {
      try {
        const data = await settingsAPI.getSettings();
        setSettings(data);
        setFormData({
          app_url: data.app_url,
          plex_client_id: data.plex_client_id,
        });
      } catch (err) {
        setError(getErrorMessage(err));
      } finally {
        setLoading(false);
      }
    };

    loadSettings();
  }, []);

  const handleInputChange = (field: keyof typeof formData, value: string) => {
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
        app_url: formData.app_url,
        plex_client_id: formData.plex_client_id,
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
          <div className="flex items-center gap-3">
            <Database className="h-8 w-8 text-accent-600" />
            <div>
              <h2 className="text-2xl font-bold text-fg">Server Settings</h2>
              <p className="text-fg-muted mt-1">Application and database configuration</p>
            </div>
          </div>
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

        <form onSubmit={handleSubmit} className="space-y-6">
          <Card>
            <h3 className="font-semibold text-fg mb-4">Application</h3>

            <div className="space-y-4">
              <Field
                id="app-url"
                label="App URL"
                hint="Public URL where this application is accessible"
              >
                <Input
                  id="app-url"
                  type="url"
                  value={formData.app_url}
                  onChange={(e) => handleInputChange("app_url", e.target.value)}
                  placeholder="https://ampy3.example.com"
                  disabled={saving}
                />
              </Field>

              <Field
                id="plex-client-id"
                label="Plex Client ID"
                hint="Unique identifier for this Plex application"
              >
                <Input
                  id="plex-client-id"
                  type="text"
                  value={formData.plex_client_id}
                  onChange={(e) => handleInputChange("plex_client_id", e.target.value)}
                  placeholder="ampy3-client"
                  disabled={saving}
                />
              </Field>
            </div>
          </Card>

          <Card>
            <h3 className="font-semibold text-fg mb-4">Database</h3>
            <p className="text-sm text-fg-muted bg-bg-muted p-3 rounded">
              ℹ️ Database connection is configured at deployment time via environment variables
              (DATABASE_USERNAME, DATABASE_PASSWORD) and cannot be changed in the UI.
            </p>
          </Card>

          <div className="pt-4">
            <FormActions loading={saving} saveLabel="Save Changes" />
          </div>
        </form>
      </div>
    </div>
  );
}
