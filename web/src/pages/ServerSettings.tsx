import { Card, Field, FormActions, Input, PageLayout } from "@ui";
import { Database, Loader } from "lucide-react";
import { SettingsAlerts } from "../features/settings/SettingsAlerts";
import { useSettingsForm } from "../hooks/useSettingsForm";

export function ServerSettingsPage() {
  const { values, loading, saving, error, success, setField, save } = useSettingsForm({
    pick: (data) => ({
      app_url: data.app_url,
      plex_client_id: data.plex_client_id,
    }),
  });

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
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

  return (
    <PageLayout
      title="Server Settings"
      subtitle="Application and database configuration"
      icon={<Database className="h-6 w-6 text-accent-600" />}
      maxWidth="md"
    >
      <SettingsAlerts error={error} success={success} />

      <form onSubmit={handleSubmit} className="space-y-6">
        <Card>
          <h3 className="mb-4 text-section-title text-fg">Application</h3>

          <div className="space-y-4">
            <Field
              id="app-url"
              label="App URL"
              hint="Public URL where this application is accessible"
            >
              <Input
                id="app-url"
                type="url"
                value={String(values.app_url ?? "")}
                onChange={(e) => setField("app_url", e.target.value)}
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

        <div className="pt-4">
          <FormActions loading={saving} saveLabel="Save Changes" />
        </div>
      </form>
    </PageLayout>
  );
}
