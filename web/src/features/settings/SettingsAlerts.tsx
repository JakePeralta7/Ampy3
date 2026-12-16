import { Alert } from "@ui";
import { AlertCircle, CheckCircle2 } from "lucide-react";

interface SettingsAlertsProps {
  error: string | null;
  success?: boolean;
  successMessage?: string;
}

/** The error/success banner pair repeated by every settings screen. */
export function SettingsAlerts({
  error,
  success = false,
  successMessage = "Settings saved successfully",
}: SettingsAlertsProps) {
  return (
    <>
      {error && (
        <Alert variant="error" role="alert" className="mb-6 flex gap-3">
          <AlertCircle className="mt-0.5 h-5 w-5 shrink-0" />
          <p className="text-sm">{error}</p>
        </Alert>
      )}

      {success && (
        <Alert variant="success" role="status" className="mb-6 flex gap-3">
          <CheckCircle2 className="mt-0.5 h-5 w-5 shrink-0" />
          <p className="text-sm">{successMessage}</p>
        </Alert>
      )}
    </>
  );
}
