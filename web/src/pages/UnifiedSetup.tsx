import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert,
  Button,
  Card,
  CheckboxField,
  CompletionPanel,
  ErrorSummary,
  type ErrorSummaryItem,
  Field,
  FirstRunShell,
  Input,
  SetupStep,
  SetupWizard,
  type SetupWizardStep,
} from "@ui";
import { applyServerFieldErrors, formErrorsToSummaryItems, RhfField, zodResolver } from "@ui/forms";
import { AlertCircle, Loader2, Server, Wifi, WifiOff } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { useController, useForm, useFormState } from "react-hook-form";
import { Navigate, useNavigate, useSearchParams } from "react-router-dom";
import { toast } from "sonner";
import { z } from "zod";
import { ApiError, isUnauthorizedError } from "../api/client";
import { QUERY_KEYS } from "../api/query-keys";
import { type PlexResource, settingsAPI } from "../api/settings";
import { Ampy3Icon } from "../components/ui/Ampy3Icon";
import { useUpdateSettings } from "../hooks/useAppSettings";
import { invalidateSetupProbes, primeSetupProbes, useSettingsProbe } from "../hooks/useSetupProbes";
import { ICONS } from "../lib/icons";
import { getErrorMessage } from "../lib/utils";

type WizardStage = "system" | "target" | "complete";

// Rule-by-rule mirror of the previous hand-rolled validateSystemConfig:
// setup_token: trim-empty -> required (the submitted value itself is NOT
// trimmed, exactly as before). secret_key: trim-empty -> required, else
// raw length < 32 -> too short. require_auth: no rule (checkbox state).
const systemSetupSchema = z.object({
  setup_token: z
    .string()
    .refine(
      (value) => value.trim().length > 0,
      "Setup token is required (see docker compose logs)",
    ),
  secret_key: z.string().superRefine((value, ctx) => {
    if (!value.trim()) {
      ctx.addIssue({ code: "custom", message: "Secret key is required" });
    } else if (value.length < 32) {
      ctx.addIssue({ code: "custom", message: "Secret key must be at least 32 characters" });
    }
  }),
  require_auth: z.boolean(),
});
type SystemSetupValues = z.infer<typeof systemSetupSchema>;

const PAGE_TITLE = "Set up Ampy3";

// The finished state is rendered as a CompletionPanel rather than a wizard
// step the user acts on, but it stays in the indicator so the step count is
// stable and matches the previous three-segment progress display.
const WIZARD_STEPS: SetupWizardStep[] = [
  { id: "system", label: "System settings" },
  { id: "target", label: "Sync target" },
  { id: "complete", label: "Complete" },
];

// AT1 semantics: a wrong token — or any token once the 10-attempt budget is
// exhausted — is rejected with the preserved 401. Only a service restart
// mints a new per-boot token.
const TOKEN_INVALID_MESSAGE =
  "That setup token isn't valid. Check docker compose logs for the token printed at startup " +
  "and try again. If the token was invalidated after too many failed attempts, restart Ampy3 " +
  "to mint a new one.";

export function UnifiedSetupPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [searchParams] = useSearchParams();

  const settingsProbe = useSettingsProbe();
  const targetsQuery = useQuery({
    queryKey: QUERY_KEYS.targets,
    queryFn: ({ signal }) => settingsAPI.listTargets(signal),
  });
  const updateSettingsMutation = useUpdateSettings();

  const [step, setStep] = useState<WizardStage>("system");
  const [setupComplete, setSetupComplete] = useState(false);
  const [submittingSystem, setSubmittingSystem] = useState(false);
  const [savingTarget, setSavingTarget] = useState(false);
  const [fetchingServers, setFetchingServers] = useState(false);
  const [serversError, setServersError] = useState<string | null>(null);

  // System-step form (React Hook Form + zod via the ui-components forms
  // bridge). The hook lives on the page, not inside the step, so values
  // survive the step unmounting on step change exactly as the old
  // page-level useState did; shouldUnregister:false keeps unmounted
  // field values in the form store. shouldFocusError stays false: this
  // wizard's failed-submit focus contract is the ErrorSummary
  // empty->non-empty focus (see summaryErrors below), as before.
  const systemForm = useForm<SystemSetupValues>({
    resolver: zodResolver(systemSetupSchema),
    defaultValues: { secret_key: "", require_auth: false, setup_token: "" },
    mode: "onSubmit",
    reValidateMode: "onChange",
    shouldUnregister: false,
    shouldFocusError: false,
  });
  const { clearErrors, getValues, setValue } = systemForm;
  const { errors: systemFormErrors } = useFormState({ control: systemForm.control });
  // The bridge has no checkbox field; this controller (kept on the page,
  // so it stays registered across step changes) adapts CheckboxField's
  // boolean onChange, per the bridge's custom-control guidance.
  const requireAuthController = useController({
    name: "require_auth",
    control: systemForm.control,
  });
  const requireAuth = requireAuthController.field.value;
  const [targetErrors, setTargetErrors] = useState<Record<string, string>>({});
  const [formError, setFormError] = useState<string | null>(null);

  const [selectedTarget, setSelectedTarget] = useState<{
    serverIdx: number;
    connIdx: number;
  } | null>(null);
  const [servers, setServers] = useState<PlexResource[]>([]);
  const [manualMode, setManualMode] = useState(false);
  // Manual-mode target selection comes from the factory metadata payload
  // (GET /v1/targets/), so a new target appears here with no page edits.
  const targetInfos = targetsQuery.data ?? [];
  const [targetType, setTargetType] = useState<string>("");
  const [manualConfig, setManualConfig] = useState<Record<string, string>>({});
  const selectedTargetInfo = targetInfos.find((target) => target.id === targetType);

  const serversRequested = useRef(false);
  const completionHeadingRef = useRef<HTMLHeadingElement>(null);
  const completionTimerRef = useRef<number | null>(null);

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

  useEffect(() => {
    const previousTitle = document.title;
    document.title = PAGE_TITLE;
    return () => {
      document.title = previousTitle;
    };
  }, []);

  // Check if setup is already complete via the settings probe query
  // (suppressed 401 -> plain query error): any failure simply leaves the
  // user on the wizard - a probe error is never treated as "setup
  // complete" and never bounces them away from /setup. The complete-step
  // redirect fires only when a probe result lands while the finished
  // state shows (manual-branch priming lands before it, leaving the
  // panel to its own auto-redirect, as before).
  const completeAtRef = useRef(0);
  useEffect(() => {
    if (step === "complete") completeAtRef.current = Date.now();
  }, [step]);
  useEffect(() => {
    const data = settingsProbe.data;
    if (!data) return;
    if (settingsProbe.error) return;
    if (data.secret_key_set) {
      // Restore auth mode across the full-page OAuth redirect so the
      // target step knows to show the Plex server picker.
      if (getValues("require_auth") !== data.require_auth) {
        setValue("require_auth", data.require_auth);
      }

      if (step === "complete") {
        if (settingsProbe.dataUpdatedAt > completeAtRef.current) {
          // Setup finished — go to the app.
          setSetupComplete(true);
          navigate("/", { replace: true });
        }
      } else if (step === "system" && searchParams.get("step") !== "target") {
        // Setup was already started in a previous visit and we are not
        // returning from the OAuth callback — leave the wizard.
        setSetupComplete(true);
      }
    }
  }, [
    settingsProbe.data,
    settingsProbe.dataUpdatedAt,
    settingsProbe.error,
    step,
    searchParams,
    navigate,
    getValues,
    setValue,
  ]);

  // Handle setup mode redirect from OAuth callback
  useEffect(() => {
    const setupStep = searchParams.get("step");
    if (setupStep === "target" && step === "system") {
      setStep("target");
    }
  }, [searchParams, step]);

  // Target metadata projection (shared targets query): the first listed
  // target becomes the preselected type. A failed read renders no manual
  // choices and leaves the wizard put, as the old effect did.
  useEffect(() => {
    if (targetsQuery.data?.length) {
      setTargetType((prev) => prev || targetsQuery.data[0]?.id || "");
    }
  }, [targetsQuery.data]);

  // Restore the old retry-on-entry gate: the mount read may have failed
  // while unauthenticated (the endpoint can deny pre-setup, and 401s do
  // not retry), leaving manual choices empty for the whole wizard.
  // Entering the manual target step with no targets loaded re-attempts.
  useEffect(() => {
    if (step === "target" && !requireAuth && targetsQuery.data === undefined) {
      void targetsQuery.refetch();
    }
  }, [step, requireAuth, targetsQuery.data, targetsQuery.refetch]);

  // Fetch servers once when entering the target step with auth enabled.
  useEffect(() => {
    if (step === "target" && requireAuth && !serversRequested.current) {
      serversRequested.current = true;
      fetchPlexServers();
    }
  }, [step, requireAuth, fetchPlexServers]);

  // The wizard renders its own heading focus on step change; the completion
  // panel replaces the wizard, so move focus to its heading here.
  useEffect(() => {
    if (step === "complete") {
      completionHeadingRef.current?.focus();
    }
  }, [step]);

  // Clear the completion auto-redirect timer on unmount.
  useEffect(
    () => () => {
      if (completionTimerRef.current !== null) {
        window.clearTimeout(completionTimerRef.current);
      }
    },
    [],
  );

  if (setupComplete) {
    return <Navigate to="/" replace />;
  }

  const submitSystemConfig = async (values: SystemSetupValues) => {
    setSubmittingSystem(true);
    try {
      await settingsAPI.setup(values);
      // The probes still hold the pre-setup answer; drop them (and the
      // regular settings key) so the next guard sees secret_key_set=true.
      invalidateSetupProbes(queryClient);
      void queryClient.invalidateQueries({ queryKey: QUERY_KEYS.settings });

      if (values.require_auth) {
        // Redirect to Plex OAuth with setup mode
        window.location.href = "/api/auth/plex/login?setup=true";
      } else {
        setStep("target");
      }
    } catch (err) {
      if (isUnauthorizedError(err)) {
        // Preserved AT1 401: wrong or budget-exhausted setup token. Surface
        // it on the token field with the restart recovery named, via the
        // bridge server-error mapper. focusFirst stays false so the
        // ErrorSummary empty->non-empty focus (unchanged) wins, matching
        // the pre-migration focus contract.
        applyServerFieldErrors(
          systemForm,
          { setup_token: TOKEN_INVALID_MESSAGE },
          { order: ["setup_token"], focusFirst: false },
        );
      } else if (err instanceof ApiError && err.status === 409) {
        setFormError("Setup is already complete. Reload the page or sign in.");
      } else {
        setFormError(getErrorMessage(err, "Failed to save system configuration"));
      }
    } finally {
      setSubmittingSystem(false);
    }
  };

  const handleSystemConfigSubmit = () => {
    // Every Save attempt clears the form-level error first, as before;
    // client validation (the zod resolver) then decides whether the
    // submit runs at all - invalid input never reaches the API.
    setFormError(null);
    void systemForm.handleSubmit(submitSystemConfig)();
  };

  const generateSecretKey = () => {
    // Generate a 64-character hex string (32 random bytes = 64 hex chars)
    const randomBytes = new Uint8Array(32);
    crypto.getRandomValues(randomBytes);
    const secretKey = Array.from(randomBytes)
      .map((b) => b.toString(16).padStart(2, "0"))
      .join("");
    setValue("secret_key", secretKey);
    // Mirrors the old clear-on-generate of the secret_key field error.
    clearErrors("secret_key");
  };

  const finishSetup = () => {
    setStep("complete");
    // Preserve the previous behaviour: show the finished state briefly,
    // then redirect to the dashboard (the panel CTA does the same at once).
    completionTimerRef.current = window.setTimeout(() => {
      navigate("/", { replace: true });
    }, 1500);
  };

  const handleTargetSetup = async () => {
    setFormError(null);
    setTargetErrors({});

    if (requireAuth) {
      // Auth mode: select from discovered servers. The primary action is
      // disabled until a server/connection is selected, so this is only a
      // defensive guard.
      if (selectedTarget === null) {
        return;
      }

      setSavingTarget(true);
      try {
        const server = servers[selectedTarget.serverIdx];
        const conn = server.connections[selectedTarget.connIdx];

        await settingsAPI.setupPlexTarget(conn.uri, server.client_identifier);
        invalidateSetupProbes(queryClient);
        void queryClient.invalidateQueries({ queryKey: QUERY_KEYS.settings });

        toast.success("Plex server configured successfully!");
        finishSetup();
      } catch (err) {
        setFormError(getErrorMessage(err, "Failed to setup Plex server"));
      } finally {
        setSavingTarget(false);
      }
    } else if (manualMode) {
      // Manual mode: fields are projected from the selected target's
      // factory metadata — required fields validate, every declared key
      // is submitted (empty optional keys included, as before).
      const target = targetInfos.find((entry) => entry.id === targetType);
      if (!target) {
        return;
      }
      const newErrors: Record<string, string> = {};
      for (const field of target.config_fields) {
        if (field.required && !(manualConfig[field.key] ?? "").trim()) {
          newErrors[field.key] = `${field.label} is required`;
        }
      }
      if (Object.keys(newErrors).length > 0) {
        setTargetErrors(newErrors);
        return;
      }

      setSavingTarget(true);
      try {
        const payload: Record<string, string> = {};
        for (const field of target.config_fields) {
          payload[field.key] = manualConfig[field.key] ?? "";
        }
        const updated = await updateSettingsMutation.mutateAsync(payload);
        primeSetupProbes(queryClient, updated);

        toast.success(
          `${target.display_name || target.name || target.id} configured successfully!`,
        );
        finishSetup();
      } catch (err) {
        setFormError(getErrorMessage(err, `Failed to configure ${target.id} server`));
      } finally {
        setSavingTarget(false);
      }
    }
    // No target type chosen yet: the primary action stays disabled until a
    // target is selected, so there is nothing to submit.
  };

  // ErrorSummary stays mounted from the first render (error-free) so its
  // empty-to-non-empty transition on a failed submit moves focus to the
  // summary; conditionally rendering it would mount it with errors already
  // present and suppress that focus.
  const summaryErrors: ErrorSummaryItem[] = [];
  if (step === "system") {
    summaryErrors.push(
      ...formErrorsToSummaryItems(systemFormErrors, {
        order: ["setup_token", "secret_key"],
        fieldIdByName: { setup_token: "setup-token", secret_key: "secret-key" },
      }),
    );
  } else if (step === "target") {
    for (const [fieldId, message] of Object.entries(targetErrors)) {
      if (message) {
        summaryErrors.push({ fieldId, message });
      }
    }
  }
  if (formError) {
    summaryErrors.push({ message: formError });
  }

  const targetContinueDisabled = requireAuth ? selectedTarget === null : !manualMode;

  return (
    <FirstRunShell
      appName="Ampy3"
      title="Welcome to Ampy3"
      icon={<Ampy3Icon size={32} className="shrink-0" />}
      footerMeta={<span>First access is protected by a single-use setup token.</span>}
      errorRegion={<ErrorSummary errors={summaryErrors} documentTitle={PAGE_TITLE} />}
    >
      {step === "complete" ? (
        <CompletionPanel
          ref={completionHeadingRef}
          title="Setup complete!"
          description="Ampy3 is ready to use. Redirecting to dashboard..."
          ctaLabel="Open Ampy3"
          onCta={() => navigate("/", { replace: true })}
        />
      ) : (
        <SetupWizard
          steps={WIZARD_STEPS}
          currentStepId={step}
          onContinue={step === "system" ? handleSystemConfigSubmit : handleTargetSetup}
          primaryAction={
            step === "system"
              ? {
                  label: "Save and continue",
                  busy: submittingSystem,
                  busyLabel: "Saving…",
                }
              : {
                  label: "Continue",
                  busy: savingTarget,
                  busyLabel: "Saving…",
                  disabled: targetContinueDisabled,
                }
          }
        >
          {/* Step 1: System Configuration */}
          {step === "system" && (
            <SetupStep heading="Configure your system settings">
              <div className="space-y-4">
                <RhfField
                  name="setup_token"
                  control={systemForm.control}
                  id="setup-token"
                  label={
                    <>
                      Setup Token <span className="text-danger-500">*</span>
                    </>
                  }
                >
                  {(api) => (
                    <>
                      <Input
                        ref={api.ref}
                        id={api.id}
                        name={api.name}
                        type="password"
                        autoComplete="off"
                        placeholder="Token printed in the server log at startup"
                        value={api.value}
                        onChange={api.onChange}
                        onBlur={api.onBlur}
                        aria-invalid={api.invalid || undefined}
                        aria-describedby={api.describedBy}
                      />
                      <p className="text-sm text-fg-muted">
                        One-time token from the server log — run docker compose logs for this
                        deployment. If it stops working after too many failed attempts, restart
                        Ampy3 to mint a new one. It proves you control this deployment before setup
                        is claimed.
                      </p>
                    </>
                  )}
                </RhfField>

                <RhfField
                  name="secret_key"
                  control={systemForm.control}
                  id="secret-key"
                  label={
                    <>
                      Secret Key <span className="text-danger-500">*</span>
                    </>
                  }
                >
                  {(api) => (
                    <div className="flex gap-2">
                      <Input
                        ref={api.ref}
                        id={api.id}
                        name={api.name}
                        type="password"
                        autoComplete="new-password"
                        placeholder="Min 32 characters (for encryption)"
                        value={api.value}
                        onChange={api.onChange}
                        onBlur={api.onBlur}
                        aria-invalid={api.invalid || undefined}
                        aria-describedby={api.describedBy}
                        className={`flex-1 ${api.invalid ? "border-danger-500" : ""}`}
                      />
                      <Button
                        type="button"
                        variant="secondary"
                        size="sm"
                        onClick={generateSecretKey}
                      >
                        Generate
                      </Button>
                    </div>
                  )}
                </RhfField>

                <div className="pt-2">
                  <CheckboxField
                    id="require_auth"
                    label="Require authentication (Plex SSO login)"
                    checked={requireAuth}
                    onChange={(checked) => requireAuthController.field.onChange(checked)}
                  />
                </div>
              </div>
            </SetupStep>
          )}

          {/* Step 2: Target Configuration */}
          {step === "target" && (
            <SetupStep
              heading="Set up your sync target"
              intro={
                requireAuth
                  ? "You're authenticated with Plex. Select the Media Server to sync to:"
                  : "Authentication is disabled. Configure your target server manually."
              }
            >
              {requireAuth ? (
                // Auth mode: Select from discovered Plex servers
                <div className="space-y-4">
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
                </div>
              ) : (
                // No-auth mode: Manual configuration (Plex or Jellyfin)
                <div className="space-y-4">
                  {!manualMode ? (
                    <div className="flex gap-4 mb-4">
                      {targetInfos.map((target) => {
                        const iconSrc = (ICONS as Record<string, string>)[target.id.toLowerCase()];
                        return (
                          <Button
                            key={target.id}
                            type="button"
                            variant={targetType === target.id ? "primary" : "secondary"}
                            onClick={() => {
                              setTargetType(target.id);
                              setManualMode(true);
                            }}
                            className="flex-1 h-auto py-2"
                          >
                            <span className="flex flex-col items-center gap-1">
                              {iconSrc ? (
                                <img src={iconSrc} alt="" width={16} height={16} />
                              ) : (
                                <Server className="h-4 w-4" />
                              )}
                              {target.name}
                            </span>
                          </Button>
                        );
                      })}
                    </div>
                  ) : (
                    <div className="space-y-4 animate-fade-in">
                      <div className="space-y-4">
                        {selectedTargetInfo?.config_fields.map((field) => (
                          <Field
                            key={field.key}
                            id={field.key}
                            label={
                              <>
                                {field.label}
                                {field.required && <span className="text-danger-500"> *</span>}
                              </>
                            }
                            hint={field.hint || undefined}
                            error={targetErrors[field.key]}
                          >
                            <Input
                              id={field.key}
                              type={field.type}
                              placeholder={field.placeholder || undefined}
                              value={manualConfig[field.key] ?? ""}
                              onChange={(e) => {
                                setManualConfig((prev) => ({
                                  ...prev,
                                  [field.key]: e.target.value,
                                }));
                                if (targetErrors[field.key]) {
                                  setTargetErrors((prev) => ({ ...prev, [field.key]: "" }));
                                }
                              }}
                            />
                          </Field>
                        ))}
                      </div>
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        onClick={() => {
                          setManualMode(false);
                          setTargetErrors({});
                        }}
                        className="underline underline-offset-2"
                      >
                        Back to target selection
                      </Button>
                    </div>
                  )}
                </div>
              )}
            </SetupStep>
          )}
        </SetupWizard>
      )}
    </FirstRunShell>
  );
}
