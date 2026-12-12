import { Alert, Button, Card, CheckboxField, ConfirmDialog, FormActions, PageLayout } from "@ui";
import { AlertCircle, CheckCircle2, Key, Loader, Lock, RotateCcw } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { settingsAPI } from "../api/settings";
import { SettingsAlerts } from "../features/settings/SettingsAlerts";
import { useSettingsForm } from "../hooks/useSettingsForm";
import { getErrorMessage } from "../lib/utils";

export function SecuritySettingsPage() {
  const {
    values,
    settings,
    loading,
    saving,
    error,
    success,
    setField,
    save,
    setError,
    setSuccess,
    reload,
  } = useSettingsForm({
    pick: (data) => ({ require_auth: data.require_auth }),
    saveErrorMessage: "Failed to save security settings",
  });

  const [rotating, setRotating] = useState(false);
  const [rotateConfirmOpen, setRotateConfirmOpen] = useState(false);
  const [rotateSuccess, setRotateSuccess] = useState<string | null>(null);
  const [copyError, setCopyError] = useState<string | null>(null);
  const secretKeyRef = useRef<HTMLElement>(null);

  // The freshly generated key lives in the DOM only until it is copied or
  // the page goes away: wipe the node text (and any selection of it) on
  // unmount so it cannot linger in a detached/live DOM snapshot.
  useEffect(() => {
    return () => {
      if (secretKeyRef.current) secretKeyRef.current.textContent = "";
      window.getSelection()?.removeAllRanges();
    };
  }, []);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    await save((form) => ({ require_auth: Boolean(form.require_auth) }));
  };

  const handleRotateSecretKey = async () => {
    setRotateConfirmOpen(false);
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
      }

      // Refresh so the secret_key_set badge reflects the new key.
      await reload();
    } catch (err) {
      setError(getErrorMessage(err, "Failed to rotate secret key"));
    } finally {
      setRotating(false);
    }
  };

  const clearKeyFromDom = () => {
    // Remove the key from the live DOM (node text + selection) before the
    // state clear unmounts the alert.
    if (secretKeyRef.current) secretKeyRef.current.textContent = "";
    window.getSelection()?.removeAllRanges();
    setRotateSuccess(null);
  };

  const handleCopyNewKey = async () => {
    if (!rotateSuccess) return;
    const key = rotateSuccess;
    try {
      await navigator.clipboard.writeText(key);
      clearKeyFromDom();
      setCopyError(null);
      setSuccess(true);
    } catch {
      setCopyError("Clipboard unavailable — select the key and copy it manually.");
    }
  };

  const handleSelectNewKey = () => {
    if (!secretKeyRef.current) return;
    window.getSelection()?.selectAllChildren(secretKeyRef.current);
  };

  if (loading || !values) {
    return (
      <div className="flex items-center justify-center h-full">
        <Loader className="h-6 w-6 animate-spin text-fg-muted" />
      </div>
    );
  }

  const requireAuth = Boolean(values.require_auth);

  return (
    <PageLayout
      title="Security"
      subtitle="Authentication and encryption settings"
      icon={<Lock className="h-6 w-6 text-accent-600" />}
      maxWidth="md"
    >
      <SettingsAlerts error={error} success={success} />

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
              onClick={() => setRotateConfirmOpen(true)}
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
                checked={requireAuth}
                onChange={(checked) => setField("require_auth", checked)}
              />
            </fieldset>
            <span
              className={
                requireAuth ? "text-sm font-medium text-success-500" : "text-sm text-fg-muted"
              }
            >
              {requireAuth ? "Enabled" : "Disabled"}
            </span>
          </div>
          <p className="text-xs text-fg-muted">
            When enabled, users must authenticate via Plex SSO to access the application
          </p>
          {!requireAuth && (
            <p className="text-xs text-warning-700 mt-3 font-medium">
              ⚠️ Authentication is disabled. The application is publicly accessible without login.
            </p>
          )}
        </Card>

        <div className="pt-4">
          <FormActions loading={saving} saveLabel="Save Changes" />
        </div>
      </form>

      <ConfirmDialog
        open={rotateConfirmOpen}
        onCancel={() => setRotateConfirmOpen(false)}
        onConfirm={() => void handleRotateSecretKey()}
        title="Rotate Secret Key?"
        message="Rotating the secret key re-encrypts all stored credentials under a new key and invalidates every existing session — all users, including you, will be signed out and must log in again. The new key is shown once; copy it immediately or it cannot be recovered."
        confirmLabel="Rotate Secret Key"
        cancelLabel="Cancel"
        variant="danger"
        loading={rotating}
      />
    </PageLayout>
  );
}
