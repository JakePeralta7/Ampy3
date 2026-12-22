import {
  Alert,
  CheckboxField,
  Field,
  fieldErrorsToSummaryItems,
  SettingsSaveBar,
  Skeleton,
  Textarea,
} from "@ui";
import { AlertCircle } from "lucide-react";
import { useState } from "react";
import { SettingsAlerts } from "../components/Settings/SettingsAlerts";
import { useRegisterSettingsDraft } from "../components/Settings/SettingsDraftGuard";
import { SettingsErrorSummary } from "../components/Settings/SettingsErrorSummary";
import { SettingsGroupSection } from "../components/Settings/SettingsGroupSection";
import { SettingsPageLayout } from "../components/Settings/SettingsPageLayout";
import { isSettingsConditionActive, NETWORK_GROUPS } from "../components/Settings/settingsGroups";
import { RestartNotice } from "../features/settings/RestartNotice";
import { useHashTarget } from "../hooks/useHashTarget";
import { useSettingsForm } from "../hooks/useSettingsForm";

type NetworkField = "behind_proxy" | "trusted_proxies";

const NETWORK_FIELD_IDS: Record<string, string> = {
  behind_proxy: "behind-proxy",
  trusted_proxies: "trusted-proxies-input",
};

export function NetworkSettingsPage() {
  const {
    values,
    loading,
    saving,
    error,
    fieldErrors = {},
    isDirty = false,
    dirtyFields = [],
    restartRequired = [],
    success,
    setField,
    reset = () => {},
    save,
    setError = () => {},
  } = useSettingsForm<NetworkField>({
    pick: (data) => ({
      behind_proxy: Boolean(data.behind_proxy),
      trusted_proxies: data.trusted_proxies ?? [],
    }),
    saveErrorMessage: "Failed to save network settings",
  });
  // Keep the raw textarea text so pressing Enter keeps an empty line. Deriving
  // the value from the filtered array dropped every newline as it was typed.
  const [trustedProxiesDraft, setTrustedProxiesDraft] = useState<string | null>(null);
  const hashTarget = useHashTarget();

  const handleReset = () => {
    reset();
    setTrustedProxiesDraft(null);
  };

  useRegisterSettingsDraft("network", "Network settings", isDirty, handleReset);

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!values) return;
    setError(null);
    await save((form) => ({
      behind_proxy: Boolean(form.behind_proxy),
      trusted_proxies: (form.trusted_proxies ?? []) as string[],
    }));
  };

  if (loading || !values) {
    return (
      <SettingsPageLayout title="Network" subtitle="Reverse proxy configuration" maxWidth="md">
        <div className="space-y-4">
          <Skeleton className="h-12 w-64" />
          <Skeleton className="h-32" />
          <Skeleton className="h-24" />
          <Skeleton className="h-10 w-24" />
        </div>
      </SettingsPageLayout>
    );
  }

  const behindProxy = Boolean(values.behind_proxy);
  const trustedProxies = values.trusted_proxies as string[];
  const trustedProxiesText = trustedProxiesDraft ?? trustedProxies.join("\n");
  const summaryErrors = fieldErrorsToSummaryItems(fieldErrors, {
    order: ["behind_proxy", "trusted_proxies"],
    fieldIdByName: NETWORK_FIELD_IDS,
  });
  if (summaryErrors.length === 0 && error) {
    summaryErrors.push({ message: error });
  }
  const groupState = (group: (typeof NETWORK_GROUPS)[number]) => ({
    dirtyFields,
    errors: fieldErrors,
    restartRequired,
    hashTarget,
    conditionActive: isSettingsConditionActive(group, values),
  });
  const [reverseProxyGroup, trustedProxiesGroup] = NETWORK_GROUPS;

  return (
    <SettingsPageLayout title="Network" subtitle="Reverse proxy configuration" maxWidth="md">
      <SettingsErrorSummary errors={summaryErrors} documentTitle="Network" className="mb-6" />
      <SettingsAlerts error={error} success={success} />
      <RestartNotice keys={restartRequired} className="mb-6" />

      <form onSubmit={handleSubmit} className="space-y-6 pb-20" noValidate>
        <SettingsGroupSection group={reverseProxyGroup} stateInput={groupState(reverseProxyGroup)}>
          <div className="space-y-4">
            <div className="space-y-2">
              <CheckboxField
                id="behind-proxy"
                label="Behind a reverse proxy (nginx, Traefik, Cloudflare, etc.)"
                checked={behindProxy}
                onChange={(checked) => setField("behind_proxy", checked)}
                hint="Enable when Ampy3 runs behind a reverse proxy. Allows the app to read X-Forwarded-For headers to identify the real client IP for rate limiting. Only trust this header when the request originates from a trusted proxy IP."
              />
            </div>

            <SettingsGroupSection
              group={trustedProxiesGroup}
              stateInput={groupState(trustedProxiesGroup)}
              headingLevel={3}
            >
              <div className="space-y-4">
                <Field
                  id="trusted-proxies-input"
                  label="Trusted proxy IP ranges (CIDR)"
                  hint="Enter one CIDR range per line. Only requests from these IP ranges will have their X-Forwarded-For headers trusted. Examples: 10.0.0.0/8, 192.168.1.0/24, 172.17.0.1/32"
                  error={fieldErrors.trusted_proxies}
                >
                  <Textarea
                    id="trusted-proxies-input"
                    value={trustedProxiesText}
                    onChange={(e) => {
                      const next = e.target.value;
                      // Keep the draft (including blank lines); store only the
                      // non-empty ranges the backend parses.
                      setTrustedProxiesDraft(next);
                      setField(
                        "trusted_proxies",
                        next
                          .split("\n")
                          .map((line) => line.trim())
                          .filter((line) => line.length > 0),
                      );
                    }}
                    placeholder={"10.0.0.0/8\n192.168.0.0/16\n172.17.0.1/32"}
                    rows={6}
                    className="font-mono"
                  />
                </Field>

                {behindProxy && trustedProxies.length === 0 && (
                  <Alert variant="error">
                    <div className="flex gap-3">
                      <AlertCircle className="mt-0.5 h-5 w-5 shrink-0" />
                      <div>
                        <div className="font-medium">Warning: No trusted proxies configured</div>
                        <p className="text-sm">
                          Enabling 'Behind reverse proxy' without configuring trusted IP ranges
                          means the proxy headers will not be trusted, and rate limiting will not
                          work properly for proxied clients.
                        </p>
                      </div>
                    </div>
                  </Alert>
                )}
              </div>
            </SettingsGroupSection>
          </div>
        </SettingsGroupSection>

        <SettingsGroupSection
          group={{
            id: "about-reverse-proxies",
            title: "About reverse proxies",
            description:
              "A reverse proxy (nginx, Traefik, Cloudflare) forwards requests to Ampy3 and can add X-Forwarded-For headers naming the real client IP. Without trusted ranges every client looks like the proxy, so rate-limit buckets collapse into one.",
            fields: [],
          }}
        >
          <div className="space-y-2 text-xs text-fg-muted">
            <p>
              <strong className="text-fg">Security:</strong> Only enable proxy headers if your app
              is NOT directly reachable from the internet. Otherwise attackers can spoof
              X-Forwarded-For headers to bypass rate limits and security checks.
            </p>
            <p>
              See{" "}
              <a
                href="https://docs.ampy3.dev/getting-started/configuration#reverse-proxy"
                target="_blank"
                rel="noreferrer"
                className="text-accent-500 underline hover:text-accent-600"
              >
                Reverse proxy documentation
              </a>{" "}
              for setup examples (nginx, Traefik, Cloudflare IPs).
            </p>
          </div>
        </SettingsGroupSection>

        <SettingsSaveBar
          dirty={isDirty}
          saving={saving}
          onDiscard={handleReset}
          summary={isDirty ? "Unsaved network changes" : "No unsaved changes"}
        />
      </form>
    </SettingsPageLayout>
  );
}
