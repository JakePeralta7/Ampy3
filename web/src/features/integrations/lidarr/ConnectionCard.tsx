/**
 * Lidarr's registered integration renderer: the shared metadata-driven
 * connection card with Lidarr-specific copy, draft-test option warnings,
 * validation summary and the unmatched-artist preview/approval section.
 */
import { Alert, fieldErrorsToSummaryItems } from "@ui";
import { SettingsErrorSummary } from "../../../components/Settings/SettingsErrorSummary";
import { draftSelectOptionsFromTest, fieldUsesDraftTestSelectOptions } from "../connectionDraft";
import type { ConnectionCardDetailsContext } from "../GenericConnectionCard";
import { type ConnectionCardCopy, GenericConnectionCard } from "../GenericConnectionCard";
import type { IntegrationRendererProps } from "../rendererRegistry";
import { LIDARR_CONNECTION_MESSAGES, lidarrConnectionNextStep } from "./connectionPresentation";
import { LidarrPreviewSection } from "./PreviewSection";

const LIDARR_CONNECTION_COPY: ConnectionCardCopy = {
  changeTitle: (integrationName) => `Change ${integrationName} server?`,
  changeMessage: (integrationName) =>
    `Changing the ${integrationName} URL points Ampy3 at a different server and retires pending artist-add runs for the previous server. Artists already added in ${integrationName} are not removed.`,
  changeConfirmLabel: "Change server and save",
  disconnectTitle: () => "Disconnect Lidarr?",
  disconnectMessage: (integrationName) =>
    `Disconnecting clears the stored API key, disables the ${integrationName} connection, and stops future artist adds. Artists already added in ${integrationName} are not removed.`,
};

const OPTION_UNITS: Record<string, { singular: string; plural: string }> = {
  draft_test_root_folders: { singular: "root folder", plural: "root folders" },
  draft_test_quality_profiles: { singular: "quality profile", plural: "quality profiles" },
  draft_test_metadata_profiles: { singular: "metadata profile", plural: "metadata profiles" },
};

function LidarrDetails({
  integration,
  connection,
  statusOptions: _statusOptions,
  hasCapability,
  draftState,
  canOperate,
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
        <LidarrPreviewSection
          integrationId={integration.id}
          connection={connection}
          draftState={draftState}
          canOperate={canOperate}
        />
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
