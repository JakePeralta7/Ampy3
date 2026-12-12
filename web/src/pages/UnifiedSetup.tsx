import { Alert, Button, Card, CheckboxField, Field, Input } from "@ui";
import { AlertCircle, CheckCircle, Loader2, Server, Wifi, WifiOff } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { Navigate, useNavigate, useSearchParams } from "react-router-dom";
import { toast } from "sonner";
import { type PlexResource, settingsAPI } from "../api/settings";
import { Ampy3Icon } from "../components/ui/Ampy3Icon";
import { getErrorMessage } from "../lib/utils";

type SetupStep = "system" | "target" | "complete";

interface SystemConfig {
  secret_key: string;
  require_auth: boolean;
  setup_token: string;
}

export function UnifiedSetupPage() {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();

  const [step, setStep] = useState<SetupStep>("system");
  const [setupComplete, setSetupComplete] = useState(false);
  const [submittingSystem, setSubmittingSystem] = useState(false);
  const [savingTarget, setSavingTarget] = useState(false);
  const [fetchingServers, setFetchingServers] = useState(false);
  const [serversError, setServersError] = useState<string | null>(null);

  // System config form state
  const [systemConfig, setSystemConfig] = useState<SystemConfig>({
    secret_key: "",
    require_auth: false,
    setup_token: "",
  });
  const [errors, setErrors] = useState<Record<string, string>>({});

  const [selectedTarget, setSelectedTarget] = useState<{
    serverIdx: number;
    connIdx: number;
  } | null>(null);
  const [servers, setServers] = useState<PlexResource[]>([]);
  const [manualMode, setManualMode] = useState(false);
  const [targetType, setTargetType] = useState<"plex" | "jellyfin">("plex");
  const [manualConfig, setManualConfig] = useState({
    plex_host: "",
    plex_token: "",
    jellyfin_server_url: "",
    jellyfin_api_key: "",
    jellyfin_user_id: "",
  });

  const serversRequested = useRef(false);

  const fetchPlexServers = useCallback(async () => {
    setFetchingServers(true);
    setServersError(null);
    try {
      const data = await settingsAPI.getPlexResources();
      setServers(data.servers);
      if (data.servers.length === 0) {
        setServersError(
          "No Plex Media Servers found on your account. Please check your Plex subscription or add a server manually.",
        );
      }
    } catch (err) {
      setServersError(getErrorMessage(err, "Failed to discover Plex servers"));
    } finally {
      setFetchingServers(false);
    }
  }, []);

  // Check if setup is already complete. Goes through the cached settings
  // probe (suppressed 401 -> plain rejection here): any failure simply
  // leaves the user on the wizard — a probe error is never treated as
  // "setup complete" and never bounces them away from /setup.
  useEffect(() => {
    const checkSetupStatus = async () => {
      try {
        const data = await settingsAPI.getCachedSettings();
        if (data.secret_key_set) {
          // Restore auth mode across the full-page OAuth redirect so the
          // target step knows to show the Plex server picker.
          setSystemConfig((prev) => ({ ...prev, require_auth: data.require_auth }));

          if (step === "complete") {
            // Setup finished — go to the app.
            setSetupComplete(true);
            navigate("/", { replace: true });
          } else if (step === "system" && searchParams.get("step") !== "target") {
            // Setup was already started in a previous visit and we are not
            // returning from the OAuth callback — leave the wizard.
            setSetupComplete(true);
          }
        }
      } catch {
        // Not set up yet (or probe failed): stay on the wizard.
      }
    };
    checkSetupStatus();
  }, [navigate, step, searchParams]);

  // Handle setup mode redirect from OAuth callback
  useEffect(() => {
    const setupStep = searchParams.get("step");
    if (setupStep === "target" && step === "system") {
      setStep("target");
    }
  }, [searchParams, step]);

  // Fetch servers once when entering the target step with auth enabled.
  useEffect(() => {
    if (step === "target" && systemConfig.require_auth && !serversRequested.current) {
      serversRequested.current = true;
      fetchPlexServers();
    }
  }, [step, systemConfig.require_auth, fetchPlexServers]);

  if (setupComplete) {
    return <Navigate to="/" replace />;
  }

  const validateSystemConfig = (): boolean => {
    const newErrors: Record<string, string> = {};

    if (!systemConfig.setup_token.trim()) {
      newErrors.setup_token = "Setup token is required (see the server log)";
    }

    if (!systemConfig.secret_key.trim()) {
      newErrors.secret_key = "Secret key is required";
    } else if (systemConfig.secret_key.length < 32) {
      newErrors.secret_key = "Secret key must be at least 32 characters";
    }

    setErrors(newErrors);
    return Object.keys(newErrors).length === 0;
  };

  const handleSystemConfigSubmit = async () => {
    if (!validateSystemConfig()) {
      return;
    }

    setSubmittingSystem(true);
    try {
      await settingsAPI.setup(systemConfig);
      // The cached probe still holds the pre-setup answer; drop it so the
      // next CheckSetup/UnifiedSetup probe sees secret_key_set=true.
      settingsAPI.invalidateCachedSettings();

      if (systemConfig.require_auth) {
        // Redirect to Plex OAuth with setup mode
        window.location.href = "/api/auth/plex/login?setup=true";
      } else {
        setStep("target");
      }
    } catch (err) {
      toast.error(getErrorMessage(err, "Failed to save system configuration"));
    } finally {
      setSubmittingSystem(false);
    }
  };

  const handleTargetSetup = async () => {
    if (systemConfig.require_auth) {
      // Auth mode: select from discovered servers
      if (selectedTarget === null) {
        toast.error("Please select a Plex server");
        return;
      }

      setSavingTarget(true);
      try {
        const server = servers[selectedTarget.serverIdx];
        const conn = server.connections[selectedTarget.connIdx];

        await settingsAPI.setupPlexTarget(conn.uri, server.client_identifier);
        settingsAPI.invalidateCachedSettings();

        toast.success("Plex server configured successfully!");
        setStep("complete");
        setTimeout(() => {
          navigate("/", { replace: true });
        }, 1500);
      } catch (err) {
        toast.error(getErrorMessage(err, "Failed to setup Plex server"));
      } finally {
        setSavingTarget(false);
      }
    } else if (manualMode) {
      // Manual mode: Plex or Jellyfin config
      if (targetType === "plex") {
        if (!manualConfig.plex_host.trim() || !manualConfig.plex_token.trim()) {
          toast.error("Please enter both Plex host and token");
          return;
        }

        setSavingTarget(true);
        try {
          const updated = await settingsAPI.updateSettings({
            plex_host: manualConfig.plex_host,
            plex_token: manualConfig.plex_token,
          });
          settingsAPI.primeCachedSettings(updated);

          toast.success("Plex server configured successfully!");
          setStep("complete");
          setTimeout(() => {
            navigate("/", { replace: true });
          }, 1500);
        } catch (err) {
          toast.error(getErrorMessage(err, "Failed to configure Plex server"));
        } finally {
          setSavingTarget(false);
        }
      } else {
        // Jellyfin
        if (!manualConfig.jellyfin_server_url.trim() || !manualConfig.jellyfin_api_key.trim()) {
          toast.error("Please enter Jellyfin server URL and API key");
          return;
        }

        setSavingTarget(true);
        try {
          const updated = await settingsAPI.updateSettings({
            jellyfin_server_url: manualConfig.jellyfin_server_url,
            jellyfin_api_key: manualConfig.jellyfin_api_key,
            jellyfin_user_id: manualConfig.jellyfin_user_id,
          });
          settingsAPI.primeCachedSettings(updated);

          toast.success("Jellyfin server configured successfully!");
          setStep("complete");
          setTimeout(() => {
            navigate("/", { replace: true });
          }, 1500);
        } catch (err) {
          toast.error(getErrorMessage(err, "Failed to configure Jellyfin server"));
        } finally {
          setSavingTarget(false);
        }
      }
    } else {
      // No target type chosen yet — the UI only exposes manual configuration
      // when auth is disabled.
      toast.error("Choose Plex or Jellyfin to continue");
    }
  };

  return (
    <div className="min-h-screen flex items-center justify-center bg-bg-app p-4">
      <div className="w-full max-w-lg mx-auto">
        {/* Header */}
        <div className="text-center mb-8">
          <div className="mx-auto mb-4 flex h-14 w-14 items-center justify-center rounded-xl bg-accent-500 text-accent-fg">
            <Ampy3Icon size={40} className="shrink-0" />
          </div>
          <h1 className="mb-2 text-page-title text-fg">Welcome to Ampy3</h1>
          <p className="text-sm text-fg-muted">
            {step === "system" && "Configure your system settings"}
            {step === "target" && "Set up your sync target"}
            {step === "complete" && "Setup complete!"}
          </p>
        </div>

        {/* Progress indicator */}
        <div className="flex gap-2 mb-8 justify-center">
          <div
            className={`h-2 w-8 rounded-full transition-colors ${
              step !== "system" ? "bg-accent-500" : "bg-accent-500"
            }`}
          />
          <div
            className={`h-2 w-8 rounded-full transition-colors ${
              step === "target" || step === "complete" ? "bg-accent-500" : "bg-border"
            }`}
          />
          <div
            className={`h-2 w-8 rounded-full transition-colors ${
              step === "complete" ? "bg-accent-500" : "bg-border"
            }`}
          />
        </div>

        {/* Step 1: System Configuration */}
        {step === "system" && (
          <Card className="p-6 space-y-4">
            <Field
              id="setup-token"
              label={
                <>
                  Setup Token <span className="text-danger-500">*</span>
                </>
              }
              error={errors.setup_token}
            >
              <Input
                id="setup-token"
                type="password"
                placeholder="Token printed in the server log at startup"
                value={systemConfig.setup_token}
                onChange={(e) => {
                  setSystemConfig({ ...systemConfig, setup_token: e.target.value });
                  if (errors.setup_token) {
                    setErrors({ ...errors, setup_token: "" });
                  }
                }}
              />
              <p className="text-sm text-fg-muted">
                One-time token from the server log (or the AMPY3_SETUP_TOKEN environment value). It
                proves you control this deployment before setup is claimed.
              </p>
            </Field>

            <Field
              id="secret-key"
              label={
                <>
                  Secret Key <span className="text-danger-500">*</span>
                </>
              }
              error={errors.secret_key}
            >
              <div className="flex gap-2">
                <Input
                  id="secret-key"
                  type="password"
                  placeholder="Min 32 characters (for encryption)"
                  value={systemConfig.secret_key}
                  onChange={(e) => {
                    setSystemConfig({ ...systemConfig, secret_key: e.target.value });
                    if (errors.secret_key) {
                      setErrors({ ...errors, secret_key: "" });
                    }
                  }}
                  className={`flex-1 ${errors.secret_key ? "border-danger-500" : ""}`}
                />
                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  onClick={() => {
                    // Generate a 64-character hex string (32 random bytes = 64 hex chars)
                    const randomBytes = new Uint8Array(32);
                    crypto.getRandomValues(randomBytes);
                    const secretKey = Array.from(randomBytes)
                      .map((b) => b.toString(16).padStart(2, "0"))
                      .join("");
                    setSystemConfig({ ...systemConfig, secret_key: secretKey });
                    if (errors.secret_key) {
                      setErrors({ ...errors, secret_key: "" });
                    }
                  }}
                >
                  Generate
                </Button>
              </div>
            </Field>

            <div className="pt-2">
              <CheckboxField
                id="require_auth"
                label="Require authentication (Plex SSO login)"
                checked={systemConfig.require_auth}
                onChange={(checked) => setSystemConfig({ ...systemConfig, require_auth: checked })}
              />
            </div>

            <Button
              type="button"
              onClick={handleSystemConfigSubmit}
              loading={submittingSystem}
              className="w-full"
            >
              {submittingSystem ? "Configuring..." : "Continue to Target Setup"}
            </Button>
          </Card>
        )}

        {/* Step 2: Target Configuration */}
        {step === "target" && (
          <div className="space-y-4">
            {systemConfig.require_auth ? (
              // Auth mode: Select from discovered Plex servers
              <div className="space-y-4">
                <Card className="p-6">
                  <h2 className="mb-4 text-section-title text-fg">Select Plex Server</h2>
                  <p className="text-sm text-fg-muted mb-6">
                    You're authenticated with Plex. Select the Media Server to sync to:
                  </p>

                  {fetchingServers && (
                    <div className="flex flex-col items-center gap-3 py-8">
                      <Loader2 className="h-6 w-6 animate-spin text-accent-500" />
                      <p className="text-sm text-fg-muted">Fetching your Plex servers...</p>
                    </div>
                  )}

                  {serversError && !fetchingServers && (
                    <Alert variant="error" className="text-center space-y-3">
                      <AlertCircle className="h-8 w-8 mx-auto" />
                      <p className="text-sm text-fg">{serversError}</p>
                      <Button type="button" variant="ghost" size="sm" onClick={fetchPlexServers}>
                        Retry
                      </Button>
                    </Alert>
                  )}

                  {!fetchingServers && !serversError && servers.length > 0 && (
                    <div className="space-y-3">
                      {servers.map((server, si) => (
                        <Card
                          key={server.client_identifier}
                          variant="bordered"
                          className="divide-y divide-border"
                        >
                          <div className="px-5 py-3">
                            <h3 className="font-semibold text-fg text-sm">{server.name}</h3>
                            {!server.owned && (
                              <span className="text-xs text-fg-subtle">Shared server</span>
                            )}
                          </div>
                          {server.connections.map((conn, ci) => {
                            const isSelected =
                              selectedTarget?.serverIdx === si && selectedTarget?.connIdx === ci;
                            return (
                              <Button
                                type="button"
                                variant="ghost"
                                key={conn.uri}
                                onClick={() =>
                                  setSelectedTarget({
                                    serverIdx: si,
                                    connIdx: ci,
                                  })
                                }
                                className={`w-full justify-start gap-3 rounded-none px-5 py-3 h-auto text-left hover:bg-bg-muted ${
                                  isSelected ? "bg-accent-50! hover:bg-accent-50!" : ""
                                }`}
                              >
                                <div
                                  className={`shrink-0 w-5 h-5 rounded-full border-2 flex items-center justify-center ${
                                    isSelected ? "border-accent-500" : "border-border"
                                  }`}
                                >
                                  {isSelected && (
                                    <div className="w-2.5 h-2.5 rounded-full bg-accent-500" />
                                  )}
                                </div>
                                <div className="flex-1 min-w-0">
                                  <p className="text-sm text-fg truncate">{conn.uri}</p>
                                </div>
                                {conn.local ? (
                                  <span className="shrink-0 inline-flex items-center gap-1 text-xs font-medium text-success-500 bg-success-50 rounded-full px-2 py-0.5">
                                    <Wifi size={10} />
                                    Local
                                  </span>
                                ) : (
                                  <span className="shrink-0 inline-flex items-center gap-1 text-xs font-medium text-fg-subtle bg-bg-muted rounded-full px-2 py-0.5">
                                    <WifiOff size={10} />
                                    Remote
                                  </span>
                                )}
                              </Button>
                            );
                          })}
                        </Card>
                      ))}
                    </div>
                  )}

                  {!fetchingServers && !serversError && servers.length === 0 && (
                    <Alert variant="warning" className="text-center space-y-4">
                      <AlertCircle className="h-10 w-10 mx-auto" />
                      <p className="text-sm text-fg">
                        No Plex Media Servers found on your account.
                      </p>
                      <p className="text-xs text-fg-muted">
                        Make sure you have a Plex Media Server set up and you're logged into the
                        same Plex account.
                      </p>
                      <Button type="button" variant="ghost" size="sm" onClick={fetchPlexServers}>
                        Retry Discovery
                      </Button>
                    </Alert>
                  )}

                  <Button
                    type="button"
                    onClick={handleTargetSetup}
                    disabled={selectedTarget === null}
                    loading={savingTarget}
                    className="w-full"
                  >
                    {savingTarget ? "Configuring..." : "Continue"}
                  </Button>
                </Card>
              </div>
            ) : (
              // No-auth mode: Manual configuration (Plex or Jellyfin)
              <div className="space-y-4">
                <Card className="p-6 space-y-4">
                  <h2 className="mb-4 text-section-title text-fg">Configure Sync Target</h2>
                  <p className="text-sm text-fg-muted mb-4">
                    Authentication is disabled. Configure your target server manually.
                  </p>

                  {!manualMode ? (
                    <div className="flex gap-4 mb-4">
                      <Button
                        type="button"
                        variant={targetType === "plex" ? "primary" : "secondary"}
                        onClick={() => {
                          setTargetType("plex");
                          setManualMode(true);
                        }}
                        className="flex-1 h-auto py-2"
                      >
                        <span className="flex flex-col items-center gap-1">
                          <Server className="h-4 w-4" />
                          Plex
                        </span>
                      </Button>
                      <Button
                        type="button"
                        variant={targetType === "jellyfin" ? "primary" : "secondary"}
                        onClick={() => {
                          setTargetType("jellyfin");
                          setManualMode(true);
                        }}
                        className="flex-1 h-auto py-2"
                      >
                        <span className="flex flex-col items-center gap-1">
                          <svg
                            className="h-4 w-4"
                            viewBox="0 0 24 24"
                            fill="currentColor"
                            aria-label="Jellyfin"
                          >
                            <path
                              d="M12 2L2 7l10 5 10-5-10-5zM2 17l10 5 10-5M2 12l10 5 10-5"
                              stroke="currentColor"
                              strokeWidth="2"
                              strokeLinecap="round"
                              strokeLinejoin="round"
                            />
                          </svg>
                          Jellyfin
                        </span>
                      </Button>
                    </div>
                  ) : (
                    <div className="space-y-4 animate-fade-in">
                      {targetType === "plex" && (
                        <div className="space-y-4">
                          <Field
                            id="plex-host"
                            label={
                              <>
                                Plex Host <span className="text-danger-500">*</span>
                              </>
                            }
                          >
                            <Input
                              id="plex-host"
                              type="text"
                              placeholder="192.168.1.100:32400"
                              value={manualConfig.plex_host}
                              onChange={(e) =>
                                setManualConfig({ ...manualConfig, plex_host: e.target.value })
                              }
                            />
                          </Field>

                          <Field
                            id="plex-token"
                            label={
                              <>
                                Plex API Token <span className="text-danger-500">*</span>
                              </>
                            }
                            hint={
                              <>
                                Find your token at{" "}
                                <a
                                  href="https://www.plex.tv/api/v2/user"
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  className="text-accent-500 hover:underline"
                                >
                                  plex.tv/api/v2/user
                                </a>
                              </>
                            }
                          >
                            <Input
                              id="plex-token"
                              type="password"
                              placeholder="Your Plex API token"
                              value={manualConfig.plex_token}
                              onChange={(e) =>
                                setManualConfig({ ...manualConfig, plex_token: e.target.value })
                              }
                            />
                          </Field>
                        </div>
                      )}

                      {targetType === "jellyfin" && (
                        <div className="space-y-4">
                          <Field
                            id="jellyfin-server-url"
                            label={
                              <>
                                Jellyfin Server URL <span className="text-danger-500">*</span>
                              </>
                            }
                          >
                            <Input
                              id="jellyfin-server-url"
                              type="url"
                              placeholder="http://192.168.1.100:8096"
                              value={manualConfig.jellyfin_server_url}
                              onChange={(e) =>
                                setManualConfig({
                                  ...manualConfig,
                                  jellyfin_server_url: e.target.value,
                                })
                              }
                            />
                          </Field>
                          <Field
                            id="jellyfin-api-key"
                            label={
                              <>
                                Jellyfin API Key <span className="text-danger-500">*</span>
                              </>
                            }
                          >
                            <Input
                              id="jellyfin-api-key"
                              type="password"
                              placeholder="Your Jellyfin API key"
                              value={manualConfig.jellyfin_api_key}
                              onChange={(e) =>
                                setManualConfig({
                                  ...manualConfig,
                                  jellyfin_api_key: e.target.value,
                                })
                              }
                            />
                          </Field>
                          <Field
                            id="jellyfin-user-id"
                            label="Jellyfin User ID"
                            hint="Leave empty to use the API key's associated user"
                          >
                            <Input
                              id="jellyfin-user-id"
                              type="text"
                              placeholder="Optional: specific user ID"
                              value={manualConfig.jellyfin_user_id}
                              onChange={(e) =>
                                setManualConfig({
                                  ...manualConfig,
                                  jellyfin_user_id: e.target.value,
                                })
                              }
                            />
                          </Field>
                        </div>
                      )}

                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        onClick={() => setManualMode(false)}
                        className="underline underline-offset-2"
                      >
                        Back to target selection
                      </Button>
                    </div>
                  )}

                  {manualMode && (
                    <Button
                      type="button"
                      onClick={handleTargetSetup}
                      loading={savingTarget}
                      className="w-full"
                    >
                      {savingTarget ? "Configuring..." : "Continue"}
                    </Button>
                  )}
                </Card>
              </div>
            )}
          </div>
        )}

        {/* Step 3: Complete */}
        {step === "complete" && (
          <Card className="p-6 text-center space-y-4">
            <CheckCircle className="h-12 w-12 mx-auto text-success-500" />
            <div>
              <h2 className="text-lg font-semibold text-fg mb-1">Setup Complete!</h2>
              <p className="text-sm text-fg-muted">
                Ampy3 is ready to use. Redirecting to dashboard...
              </p>
            </div>
          </Card>
        )}
      </div>
    </div>
  );
}
