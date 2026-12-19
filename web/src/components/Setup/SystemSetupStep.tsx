import { Button, CheckboxField, Input, SetupStep } from "@ui";
import { RhfField } from "@ui/forms";
import type { UseControllerReturn, UseFormReturn } from "react-hook-form";
import type { SystemSetupValues } from "../../hooks/useSetupWizard";

interface SystemSetupStepProps {
  systemForm: UseFormReturn<SystemSetupValues>;
  requireAuthController: UseControllerReturn<SystemSetupValues, "require_auth">;
  requireAuth: boolean;
  onGenerateSecretKey: () => void;
}

/** First wizard step: setup token, master secret and the auth-mode choice. */
export function SystemSetupStep({
  systemForm,
  requireAuthController,
  requireAuth,
  onGenerateSecretKey,
}: SystemSetupStepProps) {
  return (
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
                One-time token from the server log — run docker compose logs for this deployment. If
                it stops working after too many failed attempts, restart Ampy3 to mint a new one. It
                proves you control this deployment before setup is claimed.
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
              <Button type="button" variant="secondary" size="sm" onClick={onGenerateSecretKey}>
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
  );
}
