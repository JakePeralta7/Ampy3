/**
 * Lidarr's registered integration renderer: the shared metadata-driven
 * connection card with Lidarr-specific copy, draft-test option warnings,
 * validation summary and a link to the dedicated Missing Artists page.
 */
import { Alert, buttonVariants, fieldErrorsToSummaryItems } from "@ui";
import { Link } from "react-router-dom";
import { SettingsErrorSummary } from "../../../components/Settings/SettingsErrorSummary";
import { draftSelectOptionsFromTest, fieldUsesDraftTestSelectOptions } from "../connectionDraft";
import type { ConnectionCardDetailsContext } from "../GenericConnectionCard";
import { type ConnectionCardCopy, GenericConnectionCard } from "../GenericConnectionCard";
import type { IntegrationRendererProps } from "../rendererRegistry";
import { LIDARR_CONNECTION_MESSAGES, lidarrConnectionNextStep } from "./connectionPresentation";

const LIDARR_CONNECTION_COPY: ConnectionCardCopy = {
  changeTitle: (integrationName) => `Change ${integrationName} server?`,
  changeMessage: (integrationName) =>
    `Changing the ${integrationName} URL points Ampy3 at a different server and retires pending artist-add runs for the previous server. Artists already added in ${integrationName} are not removed.`,
  changeConfirmLabel: "Change server and save",
  disconnectTitle: () => "Disconnect Lidarr?",
  disconnectMessage: (integrationName) =>
    `Disconnecting clears the stored API key, disables the ${integrationName} connection, and stops future artist adds. Artists already added in ${integrationName} are not removed.`,
  previewPushDescription: (integrationName) =>
    `Enable connection turns on the Missing Artists listing and artist-add operations. Automatic ${integrationName} adds after sync are not available yet.`,
};

const OPTION_UNITS: Record<string, { singular: string; plural: string }> = {
  draft_test_root_folders: { singular: "root folder", plural: "root folders" },
  draft_test_quality_profiles: { singular: "quality profile", plural: "quality profiles" },
  draft_test_metadata_profiles: { singular: "metadata profile", plural: "metadata profiles" },
};

function LidarrDetails({
  integration,
  statusOptions: _statusOptions,
  hasCapability,
  draftState,
  fieldDomId,
}: ConnectionCardDetailsContext) {
  const fields = integration.config_fields;
  const errors = fieldErrorsToSummaryItems(draftState.fieldErrors, {
    order: fields.map((field) => field.key),
    fieldIdByName: Object.fromEntries(fields.map((field) => [field.key, fieldDomId(field.key)])),
    labelByName: Object.fromEntries(fields.map((field) => [field.key, field.label])),
  });
  const warnings: string[] = [];
  if (draftState.testResult?.ok) {
    for (const field of fields) {
      if (!fieldUsesDraftTestSelectOptions(field)) continue;
      const unit = OPTION_UNITS[field.options_source ?? ""];
      if (!unit) continue;
      const options = draftSelectOptionsFromTest(field, draftState.testResult);
      const current = String(draftState.draft[field.key] ?? "").trim();
      if (options.length > 1 && current === "") {
        const noun = options.length === 1 ? unit.singular : unit.plural;
        warnings.push(`Lidarr returned ${options.length} ${noun}. Choose one before saving.`);
      }
    }
  }

  return (
    <div className="space-y-4">
      <SettingsErrorSummary errors={errors} />
      {warnings.map((warning) => (
        <Alert key={warning} variant="warning" role="status">
          <p className="text-sm">{warning}</p>
        </Alert>
      ))}
      {hasCapability("preview_push") && (
        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border pt-4">
          <div className="min-w-0">
            <h4 className="text-sm font-medium text-fg">Missing artists</h4>
            <p className="mt-1 text-xs text-fg-muted">
              Find unmatched artists and add them to Lidarr from the Missing Artists page.
            </p>
          </div>
          <Link
            to="/missing-artists"
            className={buttonVariants({
              variant: "secondary",
              size: "sm",
              className: "pointer-coarse:touch-target",
            })}
          >
            Open Missing Artists
          </Link>
        </div>
      )}
    </div>
  );
}

export function ConnectionCard(props: IntegrationRendererProps) {
  return (
    <GenericConnectionCard
      {...props}
      nextStep={lidarrConnectionNextStep}
      messages={LIDARR_CONNECTION_MESSAGES}
      copy={LIDARR_CONNECTION_COPY}
      headerTitle="Lidarr server"
      headerSubtitle="One Lidarr server shared by all sync targets."
      showAutoPush={false}
      renderDetails={(context) => <LidarrDetails {...context} />}
    />
  );
}
