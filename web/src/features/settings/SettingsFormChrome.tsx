import { type ErrorSummaryItem, type FieldErrorMap, fieldErrorsToSummaryItems } from "@ui";
import { SettingsAlerts } from "../../components/Settings/SettingsAlerts";
import { SettingsErrorSummary } from "../../components/Settings/SettingsErrorSummary";
import { RestartNotice } from "./RestartNotice";

interface SettingsSummaryErrorOptions {
  fieldErrors: FieldErrorMap;
  error: string | null;
  order: readonly string[];
  fieldIdByName: Readonly<Record<string, string>>;
}

/** Build the focused error-summary items from field errors plus the banner error. */
export function useSettingsSummaryErrors({
  fieldErrors,
  error,
  order,
  fieldIdByName,
}: SettingsSummaryErrorOptions): ErrorSummaryItem[] {
  const summaryErrors = fieldErrorsToSummaryItems(fieldErrors, { order, fieldIdByName });
  if (summaryErrors.length === 0 && error) {
    summaryErrors.push({ message: error });
  }
  return summaryErrors;
}

interface SettingsFormChromeProps extends SettingsSummaryErrorOptions {
  documentTitle: string;
  success?: boolean;
  restartRequired: string[];
}

/** Shared top-of-form feedback: error summary, alert banners and restart notice. */
export function SettingsFormChrome({
  documentTitle,
  fieldErrors,
  error,
  order,
  fieldIdByName,
  success = false,
  restartRequired,
}: SettingsFormChromeProps) {
  const summaryErrors = useSettingsSummaryErrors({
    fieldErrors,
    error,
    order,
    fieldIdByName,
  });
  return (
    <>
      <SettingsErrorSummary errors={summaryErrors} documentTitle={documentTitle} className="mb-6" />
      <SettingsAlerts error={error} success={success} />
      <RestartNotice keys={restartRequired} className="mb-6" />
    </>
  );
}
