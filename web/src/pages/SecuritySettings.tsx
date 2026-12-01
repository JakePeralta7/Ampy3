import { Alert, Button, Card, CheckboxField, FormActions, PageLayout } from "@ui";
import { AlertCircle, CheckCircle2, Key, Loader, Lock, RotateCcw } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { type AppSettings, settingsAPI } from "../api/settings";
import { getErrorMessage } from "../lib/utils";

export function SecuritySettingsPage() {
  const [settings, setSettings] = useState<AppSettings | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState(false);
  const [rotating, setRotating] = useState(false);
  const [rotateSuccess, setRotateSuccess] = useState<string | null>(null);
  const [copyError, setCopyError] = useState<string | null>(null);
  const secretKeyRef = useRef<HTMLElement>(null);

  const [formData, setFormData] = useState<{ require_auth: boolean }>({
    require_auth: true,
  });

  useEffect(() => {
    const loadSettings = async () => {
      try {
        const data = await settingsAPI.getSettings();
        setSettings(data);
        setFormData({
          require_auth: data.require_auth,
        });
      } catch (err) {
        setError(getErrorMessage(err));
      } finally {
        setLoading(false);
      }
    };

    loadSettings();
  }, []);

  const handleInputChange = (field: "require_auth", value: boolean) => {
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
      const updateData = {
        require_auth: formData.require_auth,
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

  const handleRotateSecretKey = async () => {
    setError(null);
    setRotateSuccess(null);
    setCopyError(null);
    setRotating(true);

    try {
      const data = await settingsAPI.rotateSecretKey({});

      if (data.new_secret_key) {
        setRotateSuccess(data.new_secret_key);
      } else {
        setSuccess(true);
        setTimeout(() => setSuccess(false), 3000);
      }

      // Refresh settings to update secret_key_set status
      const freshSettings = await settingsAPI.getSettings();
      setSettings(freshSettings);
    } catch (err) {
      setError(getErrorMessage(err, "Failed to rotate secret key"));
    } finally {
      setRotating(false);
    }
  };

  const handleCopyNewKey = async () => {
    if (!rotateSuccess) return;
    const key = rotateSuccess;
    try {
      await navigator.clipboard.writeText(key);
      setRotateSuccess(null);
      setCopyError(null);
      setSuccess(true);
      setTimeout(() => setSuccess(false), 3000);
    } catch {
      setCopyError("Clipboard unavailable — select the key and copy it manually.");
    }
  };

  const handleSelectNewKey = () => {
    if (!secretKeyRef.current) return;
    window.getSelection()?.selectAllChildren(secretKeyRef.current);
  };

  if (loading) {
    return (
      <div className="flex items-center justify-center h-full">
        <Loader className="h-6 w-6 animate-spin text-fg-muted" />
      </div>
    );
  }

  return (
    <PageLayout
      title="Security"
      subtitle="Authentication and encryption settings"
      icon={<Lock className="h-6 w-6 text-accent-600" />}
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

      {rotateSuccess && (
        <Alert variant="success" className="mb-6 space-y-3">
          <div className="flex items-center gap-3">
            <Key className="h-5 w-5 shrink-0" />
            <div className="flex-1 text-fg">
              <p className="font-medium">New Secret Key Generated</p>
              <p className="text-sm text-fg-muted">
                Copy this key immediately — it will not be shown again.
              </p>
            </div>
          </div>
          <div className="flex gap-2">
            <code
              ref={secretKeyRef}
              className="flex-1 bg-bg-inset px-3 py-2 rounded text-sm font-mono break-all text-fg"
            >
              {rotateSuccess}
            </code>
            <Button type="button" onClick={handleCopyNewKey} variant="secondary" size="sm">
              Copy
            </Button>
            <Button type="button" onClick={handleSelectNewKey} variant="ghost" size="sm">
              Select
            </Button>
          </div>
          {copyError && <p className="text-xs text-danger-500">{copyError}</p>}
        </Alert>
      )}

      <form onSubmit={handleSubmit} className="space-y-6">
        <Card>
          <h3 className="mb-4 text-section-title text-fg">Secret Key</h3>
          <div className="flex items-center gap-3">
            {settings?.secret_key_set ? (
              <>
                <CheckCircle2 className="h-5 w-5 text-success-500" />
                <span className="text-sm text-fg-muted">
                  Secret key is configured and encrypted at rest
                </span>
              </>
            ) : (
              <>
                <AlertCircle className="h-5 w-5 text-warning-700" />
                <span className="text-sm text-fg-muted">Secret key is not configured</span>
              </>
            )}
          </div>
          <p className="text-xs text-fg-muted mt-3">
            The secret key is used to encrypt sensitive credentials at rest and sign session
            cookies. It cannot be viewed or changed via this interface.
          </p>
          <div className="mt-4 pt-4 border-t border-border">
            <Button
              type="button"
              onClick={handleRotateSecretKey}
              disabled={saving || rotating}
              variant="secondary"
              icon={<RotateCcw size={14} />}
              className="gap-2"
            >
              {rotating ? (
                <>
                  <Loader className="h-4 w-4 animate-spin" />
                  Rotating...
                </>
              ) : (
                "Rotate Secret Key"
              )}
            </Button>
            <p className="text-xs text-fg-muted ml-2">
              Generates a new secret key and re-encrypts all sensitive config.
            </p>
          </div>
        </Card>

        <Card>
          <div className="mb-3 flex items-center justify-between gap-3">
            <fieldset disabled={saving}>
              <CheckboxField
                id="require_auth"
                label="Require Authentication"
                checked={formData.require_auth}
                onChange={(checked) => handleInputChange("require_auth", checked)}
              />
            </fieldset>
            <span
              className={
                formData.require_auth
                  ? "text-sm font-medium text-success-500"
                  : "text-sm text-fg-muted"
              }
            >
              {formData.require_auth ? "Enabled" : "Disabled"}
            </span>
          </div>
          <p className="text-xs text-fg-muted">
            When enabled, users must authenticate via Plex SSO to access the application
          </p>
          {!formData.require_auth && (
            <p className="text-xs text-warning-700 mt-3 font-medium">
              ⚠️ Authentication is disabled. The application is publicly accessible without login.
            </p>
          )}
        </Card>

        <div className="pt-4">
          <FormActions loading={saving} saveLabel="Save Changes" />
        </div>
      </form>
    </PageLayout>
  );
}
