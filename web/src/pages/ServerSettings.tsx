import { Card, ErrorSummary, Field, fieldErrorsToSummaryItems, Input, SettingsSaveBar } from "@ui";
import { Database, Loader } from "lucide-react";
import { SettingsAlerts } from "../components/Settings/SettingsAlerts";
import { useRegisterSettingsDraft } from "../components/Settings/SettingsDraftGuard";
import { SettingsPageLayout } from "../components/Settings/SettingsPageLayout";
import { RestartNotice } from "../features/settings/RestartNotice";
import { useSettingsForm } from "../hooks/useSettingsForm";

type ServerField = "app_url" | "plex_client_id";

const SERVER_FIELD_IDS: Record<string, string> = {
  app_url: "app-url",
  plex_client_id: "plex-client-id",
};

export function ServerSettingsPage() {
  const {
    values,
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
  } = useSettingsForm<ServerField>({
    pick: (data) => ({
      app_url: data.app_url,
      plex_client_id: data.plex_client_id,
    }),
    saveErrorMessage: "Failed to save server settings",
  });

  useRegisterSettingsDraft("server", "Server settings", isDirty, reset);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    await save((form) => ({
      app_url: String(form.app_url ?? ""),
      plex_client_id: String(form.plex_client_id ?? ""),
    }));
  };

  if (loading || !values) {
    return (
      <div className="flex items-center justify-center h-full">
        <Loader className="h-6 w-6 animate-spin text-fg-muted" />
      </div>
    );
  }

  const summaryErrors = fieldErrorsToSummaryItems(fieldErrors, {
    order: ["app_url", "plex_client_id"],
    fieldIdByName: SERVER_FIELD_IDS,
  });
  if (summaryErrors.length === 0 && error) {
    summaryErrors.push({ message: error });
  }

  return (
    <SettingsPageLayout
      title="Server Settings"
      subtitle="Application and database configuration"
      icon={<Database className="h-6 w-6 text-accent-600" />}
      maxWidth="md"
    >
      <ErrorSummary errors={summaryErrors} documentTitle="Server Settings" className="mb-6" />
      <SettingsAlerts error={error} success={success} />
      <RestartNotice keys={restartRequired} className="mb-6" />

      <form onSubmit={handleSubmit} className="space-y-6" noValidate>
        <Card>
          <h3 className="mb-4 text-section-title text-fg">Application</h3>

          <div className="space-y-4">
            <Field
              id="app-url"
              label="App URL"
              hint="Public origin used for OAuth redirects and CORS. Validated and normalized to scheme://host[:port]; takes effect immediately after saving. The legacy APP_URL environment variable is imported once when no stored value exists and ignored afterwards."
              error={fieldErrors.app_url}
            >
              <Input
                id="app-url"
                type="url"
                value={String(values.app_url ?? "")}
                onChange={(e) => setField("app_url", e.target.value)}
                placeholder="https://ampy3.example.test"
                disabled={saving}
              />
            </Field>

            <Field
              id="plex-client-id"
              label="Plex Client ID"
              hint="Unique identifier for this Plex application. Changes apply immediately."
              error={fieldErrors.plex_client_id}
            >
              <Input
                id="plex-client-id"
                type="text"
                value={String(values.plex_client_id ?? "")}
                onChange={(e) => setField("plex_client_id", e.target.value)}
                placeholder="ampy3-client"
                disabled={saving}
              />
            </Field>
          </div>
        </Card>

        <Card>
          <h3 className="mb-4 text-section-title text-fg">Database</h3>
          <p className="rounded bg-bg-muted p-3 text-sm text-fg-muted">
            ℹ️ Database connection is configured at deployment time via environment variables
            (DATABASE_USERNAME, DATABASE_PASSWORD) and cannot be changed in the UI.
          </p>
        </Card>

        <SettingsSaveBar
          dirty={isDirty}
          saving={saving}
          onDiscard={() => reset()}
          summary={isDirty ? "Unsaved server changes" : "No unsaved changes"}
        />
      </form>
    </SettingsPageLayout>
  );
}
