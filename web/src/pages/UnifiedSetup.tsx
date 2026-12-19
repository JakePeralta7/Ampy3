import {
  CompletionPanel,
  ErrorSummary,
  FirstRunShell,
  SetupWizard,
  type SetupWizardStep,
} from "@ui";
import { Navigate } from "react-router-dom";
import { SystemSetupStep } from "../components/Setup/SystemSetupStep";
import { TargetSetupStep } from "../components/Setup/TargetSetupStep";
import { Ampy3Icon } from "../components/ui/Ampy3Icon";
import { SETUP_PAGE_TITLE, useSetupWizard } from "../hooks/useSetupWizard";

// The finished state is rendered as a CompletionPanel rather than a wizard
// step the user acts on, but it stays in the indicator so the step count is
// stable and matches the previous three-segment progress display.
const WIZARD_STEPS: SetupWizardStep[] = [
  { id: "system", label: "System settings" },
  { id: "target", label: "Sync target" },
  { id: "complete", label: "Complete" },
];

export function UnifiedSetupPage() {
  const wizard = useSetupWizard();

  if (wizard.setupComplete) {
    return <Navigate to="/" replace />;
  }

  return (
    <FirstRunShell
      appName="Ampy3"
      title="Welcome to Ampy3"
      icon={<Ampy3Icon size={32} className="shrink-0" />}
      footerMeta={<span>First access is protected by a single-use setup token.</span>}
      errorRegion={<ErrorSummary errors={wizard.summaryErrors} documentTitle={SETUP_PAGE_TITLE} />}
    >
      {wizard.step === "complete" ? (
        <CompletionPanel
          ref={wizard.completionHeadingRef}
          title="Setup complete!"
          description="Ampy3 is ready to use. Redirecting to dashboard..."
          ctaLabel="Open Ampy3"
          onCta={() => wizard.navigate("/", { replace: true })}
        />
      ) : (
        <SetupWizard
          steps={WIZARD_STEPS}
          currentStepId={wizard.step}
          onContinue={
            wizard.step === "system" ? wizard.handleSystemConfigSubmit : wizard.handleTargetSetup
          }
          primaryAction={
            wizard.step === "system"
              ? {
                  label: "Save and continue",
                  busy: wizard.submittingSystem,
                  busyLabel: "Saving…",
                }
              : {
                  label: "Continue",
                  busy: wizard.savingTarget,
                  busyLabel: "Saving…",
                  disabled: wizard.targetContinueDisabled,
                }
          }
        >
          {wizard.step === "system" && (
            <SystemSetupStep
              systemForm={wizard.systemForm}
              requireAuthController={wizard.requireAuthController}
              requireAuth={wizard.requireAuth}
              onGenerateSecretKey={wizard.generateSecretKey}
            />
          )}

          {wizard.step === "target" && (
            <TargetSetupStep
              requireAuth={wizard.requireAuth}
              fetchingServers={wizard.fetchingServers}
              serversError={wizard.serversError}
              servers={wizard.servers}
              selectedTarget={wizard.selectedTarget}
              onSelectTarget={wizard.setSelectedTarget}
              onRefreshServers={wizard.fetchPlexServers}
              manualMode={wizard.manualMode}
              targetInfos={wizard.targetInfos}
              targetType={wizard.targetType}
              manualConfig={wizard.manualConfig}
              targetErrors={wizard.targetErrors}
              selectedTargetInfo={wizard.selectedTargetInfo}
              onManualConfigChange={wizard.handleManualConfigChange}
              onSelectManualTarget={wizard.selectManualTarget}
              onBackToSelection={wizard.backToTargetSelection}
            />
          )}
        </SetupWizard>
      )}
    </FirstRunShell>
  );
}
