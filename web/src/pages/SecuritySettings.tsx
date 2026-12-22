import {
  Alert,
  Badge,
  Button,
  Card,
  CheckboxField,
  ConfirmDialog,
  Field,
  fieldErrorsToSummaryItems,
  Input,
  SettingsSaveBar,
} from "@ui";
import { AlertCircle, CheckCircle2, Key, Loader, Lock, RotateCcw } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { type SettingsUpdate, settingsAPI } from "../api/settings";
import { SettingsAlerts } from "../components/Settings/SettingsAlerts";
import { useRegisterSettingsDraft } from "../components/Settings/SettingsDraftGuard";
import { SettingsErrorSummary } from "../components/Settings/SettingsErrorSummary";
import { SettingsGroupSection } from "../components/Settings/SettingsGroupSection";
import { SettingsPageLayout } from "../components/Settings/SettingsPageLayout";
import {
  isSettingsConditionActive,
  SECURITY_SSO_GROUP,
} from "../components/Settings/settingsGroups";
import { RestartNotice } from "../features/settings/RestartNotice";
import { useHashTarget } from "../hooks/useHashTarget";
import { useSettingsForm } from "../hooks/useSettingsForm";
import { getErrorMessage } from "../lib/utils";

type SecurityField =
  | "require_auth"
  | "oidc_enabled"
  | "oidc_issuer_url"
  | "oidc_client_id"
  | "oidc_redirect_uri"
  | "oidc_allowed_groups";

const SECURITY_FIELD_IDS: Record<string, string> = {
  oidc_enabled: "oidc-enabled",
  oidc_issuer_url: "oidc-issuer-url",
  oidc_client_id: "oidc-client-id",
  oidc_client_secret: "oidc-client-secret",
  oidc_redirect_uri: "oidc-redirect-uri",
  oidc_allowed_groups: "oidc-allowed-groups",
};

function validateOidcUrl(value: string, label: string): string | null {
  const trimmed = value.trim();
  if (!trimmed) return null;
  try {
    const url = new URL(trimmed);
    if (url.protocol !== "http:" && url.protocol !== "https:") {
      return `${label} must use http:// or https://`;
    }
    if (!url.hostname) {
      return `${label} must include a hostname`;
    }
    if (url.username || url.password) {
      return `${label} must not include embedded credentials`;
    }
    if (url.search || url.hash) {
      return `${label} must not include a query string or fragment`;
    }
  } catch {
    return `${label} must be an absolute http(s) URL`;
  }
  return null;
}

export function SecuritySettingsPage() {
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
    clearFieldError = () => {},
    reset = () => {},
    save,
    setError,
    setSuccess,
    reload,
  } = useSettingsForm<SecurityField>({
    pick: (data) => ({
      require_auth: data.require_auth,
      oidc_enabled: Boolean(data.oidc_enabled),
      oidc_issuer_url: data.oidc_issuer_url ?? "",
      oidc_client_id: data.oidc_client_id ?? "",
      oidc_redirect_uri: data.oidc_redirect_uri ?? "",
      oidc_allowed_groups: data.oidc_allowed_groups ?? "",
    }),
    saveErrorMessage: "Failed to save security settings",
  });

  const [rotating, setRotating] = useState(false);
  const [rotateConfirmOpen, setRotateConfirmOpen] = useState(false);
  const [rotateSuccess, setRotateSuccess] = useState<string | null>(null);
  const [copyError, setCopyError] = useState<string | null>(null);
  const secretKeyRef = useRef<HTMLElement>(null);

  // OIDC client secret is write-only: the stored value is never fetched or
  // rendered. This local input is blank unless the operator types a
  // replacement; the clear action sends an explicit JSON null on save.
  const [clientSecret, setClientSecret] = useState("");
  const [clearClientSecret, setClearClientSecret] = useState(false);
  const [localErrors, setLocalErrors] = useState<Record<string, string>>({});
  const hashTarget = useHashTarget();

  // The freshly generated key lives in the DOM only until it is copied or
  // the page goes away: wipe the node text (and any selection of it) on
  // unmount so it cannot linger in a detached/live DOM snapshot.
  useEffect(() => {
    return () => {
      if (secretKeyRef.current) secretKeyRef.current.textContent = "";
      window.getSelection()?.removeAllRanges();
    };
  }, []);

  const clearLocalError = (key: string) => {
    setLocalErrors((prev) => {
      if (!(key in prev)) return prev;
      const next = { ...prev };
      delete next[key];
      return next;
    });
  };

  const errorFor = (key: string): string | undefined => localErrors[key] ?? fieldErrors[key];

  const clearOidcErrors = () => {
    setLocalErrors((prev) => {
      const next = { ...prev };
      for (const key of Object.keys(SECURITY_FIELD_IDS)) delete next[key];
      return next;
    });
    for (const key of Object.keys(SECURITY_FIELD_IDS)) {
      clearFieldError(key);
    }
  };

  const handleReset = () => {
    reset();
    setLocalErrors({});
    setClientSecret("");
    setClearClientSecret(false);
  };

  const dirty = isDirty || clientSecret !== "" || clearClientSecret;

  useRegisterSettingsDraft("security", "Security settings", dirty, handleReset);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!values) return;
    setError(null);

    const enabled = Boolean(values.oidc_enabled);
    const issuerUrl = String(values.oidc_issuer_url ?? "").trim();
    const clientId = String(values.oidc_client_id ?? "").trim();
    const redirectUri = String(values.oidc_redirect_uri ?? "").trim();
    const allowedGroups = String(values.oidc_allowed_groups ?? "").trim();

    const errors: Record<string, string> = {};
    if (enabled && !issuerUrl) {
      errors.oidc_issuer_url = "Issuer URL is required when SSO is enabled";
    } else {
      const issuerError = validateOidcUrl(issuerUrl, "Issuer URL");
      if (issuerError) errors.oidc_issuer_url = issuerError;
    }
    if (enabled && !clientId) {
      errors.oidc_client_id = "Client ID is required when SSO is enabled";
    }
    if (enabled && !redirectUri) {
      errors.oidc_redirect_uri = "Redirect URI is required when SSO is enabled";
    } else {
      const redirectError = validateOidcUrl(redirectUri, "Redirect URI");
      if (redirectError) errors.oidc_redirect_uri = redirectError;
    }
    setLocalErrors(errors);
    if (Object.keys(errors).length > 0) return;

    const payload: SettingsUpdate = {
      require_auth: Boolean(values.require_auth),
      oidc_enabled: enabled,
      oidc_issuer_url: issuerUrl,
      oidc_client_id: clientId,
      oidc_redirect_uri: redirectUri,
      oidc_allowed_groups: allowedGroups,
    };
    if (clearClientSecret) {
      // Explicit null clears the stored secret per the API contract.
      payload.oidc_client_secret = null;
    } else if (clientSecret.trim() !== "") {
      // Non-empty replaces the stored secret; blank is omitted (keep).
      payload.oidc_client_secret = clientSecret;
    }

    const saved = await save(() => payload);
    if (saved) {
      setClientSecret("");
      setClearClientSecret(false);
      setLocalErrors({});
    }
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
      <div className="flex h-full items-center justify-center">
        <Loader className="h-6 w-6 animate-spin text-fg-muted" />
      </div>
    );
  }

  const requireAuth = Boolean(values.require_auth);
  const oidcEnabled = Boolean(values.oidc_enabled);
  const oidcSecretConfigured = Boolean(settings?.oidc_client_secret_set);
  const willReplaceSecret = clientSecret.trim() !== "" && !clearClientSecret;
  const willClearSecret = clearClientSecret && oidcSecretConfigured;

  const mergedErrors: Record<string, string> = { ...fieldErrors };
  for (const [key, value] of Object.entries(localErrors)) {
    if (value) mergedErrors[key] = value;
  }
  const summaryErrors = fieldErrorsToSummaryItems(mergedErrors, {
    order: [
      "require_auth",
      "oidc_enabled",
      "oidc_issuer_url",
      "oidc_client_id",
      "oidc_client_secret",
      "oidc_redirect_uri",
      "oidc_allowed_groups",
    ],
    fieldIdByName: SECURITY_FIELD_IDS,
  });
  if (summaryErrors.length === 0 && error) {
    summaryErrors.push({ message: error });
  }

  return (
    <SettingsPageLayout
      title="Security"
      subtitle="Authentication, single sign-on, and encryption settings"
      icon={<Lock className="h-6 w-6 text-accent-600" />}
      maxWidth="md"
    >
      <SettingsErrorSummary errors={summaryErrors} documentTitle="Security" className="mb-6" />
      <SettingsAlerts error={error} success={success} />
      <RestartNotice keys={restartRequired} className="mb-6" />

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

      <form onSubmit={handleSubmit} className="space-y-6" noValidate>
        <Card>
          <h2 className="mb-4 text-section-title text-fg">Secret Key</h2>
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
          <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
            <fieldset disabled={saving}>
              <CheckboxField
                id="require_auth"
                label="Require Authentication"
                checked={requireAuth}
                onChange={(checked) => setField("require_auth", checked)}
              />
            </fieldset>
            <Badge variant={requireAuth ? "success" : "neutral"}>
              {requireAuth ? "Enabled" : "Disabled"}
            </Badge>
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

        <SettingsGroupSection
          group={SECURITY_SSO_GROUP}
          stateInput={{
            dirtyFields:
              clientSecret !== "" || clearClientSecret
                ? [...dirtyFields, "oidc_client_secret"]
                : dirtyFields,
            errors: mergedErrors,
            restartRequired,
            hashTarget,
            conditionActive: isSettingsConditionActive(SECURITY_SSO_GROUP, values),
            secrets: { configured: oidcSecretConfigured ? 1 : 0, total: 1 },
          }}
          badges={
            <Badge variant={oidcEnabled ? "success" : "neutral"}>
              {oidcEnabled ? "Enabled" : "Disabled"}
            </Badge>
          }
        >
          <div className="space-y-4">
            <fieldset disabled={saving}>
              <CheckboxField
                id="oidc-enabled"
                label="Enable SSO (OpenID Connect)"
                checked={oidcEnabled}
                onChange={(checked) => {
                  setField("oidc_enabled", checked);
                  clearOidcErrors();
                }}
                hint="Requires an issuer URL, client ID, and redirect URI. The client secret is optional for public PKCE clients."
              />
            </fieldset>

            <Field
              id="oidc-issuer-url"
              label="Issuer URL"
              hint="Discovery is fetched from <issuer>/.well-known/openid-configuration and its issuer must match."
              error={errorFor("oidc_issuer_url")}
            >
              <Input
                id="oidc-issuer-url"
                type="url"
                value={String(values.oidc_issuer_url ?? "")}
                onChange={(e) => {
                  setField("oidc_issuer_url", e.target.value);
                  clearLocalError("oidc_issuer_url");
                }}
                placeholder="https://issuer.example.test"
                disabled={saving}
              />
            </Field>

            <Field id="oidc-client-id" label="Client ID" error={errorFor("oidc_client_id")}>
              <Input
                id="oidc-client-id"
                type="text"
                autoComplete="off"
                value={String(values.oidc_client_id ?? "")}
                onChange={(e) => {
                  setField("oidc_client_id", e.target.value);
                  clearLocalError("oidc_client_id");
                }}
                placeholder="ampy3"
                disabled={saving}
              />
            </Field>

            <Field
              id="oidc-client-secret"
              label="Client Secret"
              hint="Write-only: stored encrypted and never shown again. Leave blank to keep the stored secret."
              error={errorFor("oidc_client_secret")}
            >
              <Input
                id="oidc-client-secret"
                type="password"
                autoComplete="new-password"
                value={clientSecret}
                onChange={(e) => {
                  setClientSecret(e.target.value);
                  if (e.target.value.trim() !== "") setClearClientSecret(false);
                  clearLocalError("oidc_client_secret");
                  clearFieldError("oidc_client_secret");
                }}
                placeholder={
                  oidcSecretConfigured
                    ? "Leave blank to keep the stored secret"
                    : "Optional — leave blank for public PKCE clients"
                }
                disabled={saving}
              />
            </Field>

            <div className="flex flex-wrap items-center gap-2 text-xs text-fg-muted">
              <Badge variant={oidcSecretConfigured ? "success" : "neutral"}>
                {oidcSecretConfigured ? "Configured" : "Not configured"}
              </Badge>
              {willClearSecret ? (
                <span role="status">Stored client secret will be cleared on save.</span>
              ) : willReplaceSecret ? (
                <span role="status">Saving will replace the stored client secret.</span>
              ) : oidcSecretConfigured ? (
                <span>Stored encrypted; the value is never displayed.</span>
              ) : (
                <span>No client secret stored.</span>
              )}
            </div>

            {oidcSecretConfigured && (
              <fieldset disabled={saving}>
                <CheckboxField
                  id="oidc-clear-client-secret"
                  label="Clear stored client secret on save"
                  checked={clearClientSecret}
                  onChange={(checked) => {
                    setClearClientSecret(checked);
                    if (checked) setClientSecret("");
                    clearLocalError("oidc_client_secret");
                    clearFieldError("oidc_client_secret");
                  }}
                />
              </fieldset>
            )}

            <Field
              id="oidc-redirect-uri"
              label="Redirect URI"
              hint="Registered callback URL, for example https://ampy3.example.test/api/auth/oidc/callback"
              error={errorFor("oidc_redirect_uri")}
            >
              <Input
                id="oidc-redirect-uri"
                type="url"
                value={String(values.oidc_redirect_uri ?? "")}
                onChange={(e) => {
                  setField("oidc_redirect_uri", e.target.value);
                  clearLocalError("oidc_redirect_uri");
                }}
                placeholder="https://ampy3.example.test/api/auth/oidc/callback"
                disabled={saving}
              />
            </Field>

            <Field
              id="oidc-allowed-groups"
              label="Allowed Groups"
              hint="Comma-separated group names. Blank allows any authenticated subject; evaluated only from the validated id_token groups claim."
              error={errorFor("oidc_allowed_groups")}
            >
              <Input
                id="oidc-allowed-groups"
                type="text"
                value={String(values.oidc_allowed_groups ?? "")}
                onChange={(e) => {
                  setField("oidc_allowed_groups", e.target.value);
                  clearLocalError("oidc_allowed_groups");
                }}
                placeholder="media-admins, operators"
                disabled={saving}
              />
            </Field>
          </div>
        </SettingsGroupSection>

        <SettingsSaveBar
          dirty={dirty}
          saving={saving}
          onDiscard={handleReset}
          summary={dirty ? "Unsaved security changes" : "No unsaved changes"}
        />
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
    </SettingsPageLayout>
  );
}
