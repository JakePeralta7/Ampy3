import { Button, Card, FormField, Skeleton, StatusBadge } from "@ui";
import { CheckCircle, Info, Plug, Radio, Save, XCircle } from "lucide-react";
import { useRegisterSettingsDraft } from "../components/Settings/SettingsDraftGuard";
import { SettingsPageLayout } from "../components/Settings/SettingsPageLayout";
import { ErrorBanner } from "../components/ui/ErrorBanner";
import { DeezerIcon, YouTubeMusicIcon } from "../components/ui/SourceIcon";
import { useSources } from "../hooks/useSources";
import { SOURCE_YOUTUBE_MUSIC } from "../lib/constants";

function YouTubeMusicSection({
  authSet,
  values,
  onFieldChange,
  onTest,
  onDiscard,
  onSubmit,
  testing,
  testResult,
  saving,
  hasChanges,
}: {
  authSet: boolean;
  values: Record<string, string>;
  onFieldChange: (key: string, val: string) => void;
  onTest: () => void;
  onDiscard: () => void;
  onSubmit: () => void;
  testing: boolean;
  testResult: "pass" | "fail" | null;
  saving: boolean;
  hasChanges: boolean;
}) {
  return (
    <Card className="p-6 space-y-4">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2 text-lg font-semibold text-fg">
          <YouTubeMusicIcon size={20} />
          YouTube Music
        </div>
        <StatusBadge
          status={authSet ? "connected" : "unknown"}
          label={authSet ? "Authenticated" : "Not configured"}
        />
      </div>

      <FormField
        id={`${SOURCE_YOUTUBE_MUSIC}-auth`}
        label="Authentication (ytmusicapi browser headers JSON)"
        type="textarea"
        rows={6}
        secretSet={authSet}
        value={values.ytmusic_auth ?? ""}
        onChange={(v) => onFieldChange("ytmusic_auth", v)}
        placeholder={
          '{\n  "Authorization": "SAPISIDHASH ...",\n  "Cookie": "...",\n  "X-Goog-AuthUser": "0"\n}'
        }
      />
      <p className="text-xs text-fg-subtle">
        Paste the browser headers JSON exported by the{" "}
        <a
          href="https://ytmusicapi.readthedocs.io/en/latest/setup/browser.html"
          target="_blank"
          rel="noreferrer"
          className="underline"
        >
          ytmusicapi setup
        </a>{" "}
        flow (a flat JSON object with "Authorization" and "Cookie"). Used to fetch authenticated
        playlists and personalized Explore content.
      </p>
      <FormField
        id={`${SOURCE_YOUTUBE_MUSIC}-timeout`}
        label="Fetch timeout (seconds)"
        type="number"
        value={values.yt_dlp_timeout ?? ""}
        onChange={(v) => onFieldChange("yt_dlp_timeout", v)}
      />

      <div className="flex items-center gap-3 pt-2">
        <Button variant="secondary" onClick={onTest} disabled={testing} icon={<Plug size={14} />}>
          {testing ? "Testing..." : "Test"}
        </Button>

        {testResult === "pass" && (
          <span className="text-sm text-success-500 flex items-center gap-1">
            <CheckCircle size={14} /> Authentication successful
          </span>
        )}
        {testResult === "fail" && (
          <span className="text-sm text-danger-500 flex items-center gap-1">
            <XCircle size={14} /> Authentication failed
          </span>
        )}

        <div className="flex-1" />

        <Button variant="secondary" onClick={onDiscard} disabled={!hasChanges || saving}>
          Discard
        </Button>
        <Button onClick={onSubmit} disabled={!hasChanges || saving} icon={<Save size={14} />}>
          {saving ? "Saving..." : "Save"}
        </Button>
      </div>
    </Card>
  );
}

function DeezerSection() {
  return (
    <Card className="p-6 space-y-4">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2 text-lg font-semibold text-fg">
          <DeezerIcon size={20} />
          Deezer
        </div>
        <span className="inline-flex items-center gap-1 text-xs font-medium text-fg-subtle bg-bg-muted rounded-full px-2 py-0.5">
          <Info size={12} />
          No auth needed
        </span>
      </div>
      <p className="text-sm text-fg-muted">
        Deezer playlists are fetched through the public Deezer API — no authentication or
        configuration is required.
      </p>
    </Card>
  );
}

export function SourcesPage() {
  const {
    values,
    authSet,
    loading,
    saving,
    testing,
    testResult,
    hasChanges,
    setField,
    discard,
    testAuth,
    save,
    error,
    refresh,
  } = useSources();

  // The page is one save unit: a typed auth header or timeout edit is guarded
  // and discardable like the other Settings pages.
  useRegisterSettingsDraft("sources", "Source settings", hasChanges, discard);

  if (loading) {
    return (
      <div className="max-w-3xl p-8">
        <Skeleton />
      </div>
    );
  }

  return (
    <SettingsPageLayout
      title="Sources"
      subtitle="Configure music sources"
      icon={<Radio size={28} className="text-fg-muted" />}
      maxWidth="md"
    >
      <div className="space-y-8">
        <ErrorBanner error={error} onRetry={() => void refresh()} />
        <YouTubeMusicSection
          authSet={authSet}
          values={values}
          onFieldChange={setField}
          onTest={testAuth}
          onDiscard={discard}
          onSubmit={save}
          testing={testing}
          testResult={testResult}
          saving={saving}
          hasChanges={hasChanges}
        />
        <DeezerSection />
      </div>
    </SettingsPageLayout>
  );
}
