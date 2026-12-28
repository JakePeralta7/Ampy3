import { Alert, Button } from "@ui";
import { AlertCircle, CheckCircle2 } from "lucide-react";
import type { IntegrationTestResponse } from "../../api/integrations";

interface ConnectionTestResultProps {
  testResult: IntegrationTestResponse;
  /** Show Dispatch-style project/resolve-status details (registered renderer). */
  showProjectMetadata?: boolean;
  integrationName?: string;
  onRetry?: () => void;
  retrying?: boolean;
}

/** Draft connection-test outcome; nothing was persisted. */
export function ConnectionTestResult({
  testResult,
  showProjectMetadata = false,
  integrationName = "",
  onRetry,
  retrying = false,
}: ConnectionTestResultProps) {
  const hasProject = testResult.project_id != null || (testResult.project_name ?? "").trim() !== "";
  const hasProfileOptions =
    testResult.server_version != null ||
    (testResult.root_folders?.length ?? 0) > 0 ||
    (testResult.quality_profiles?.length ?? 0) > 0 ||
    (testResult.metadata_profiles?.length ?? 0) > 0;
  const serverLabel = [integrationName, testResult.server_version ?? ""].filter(Boolean).join(" ");
  const summaryPrefix = [testResult.instance_name?.trim(), serverLabel].filter(Boolean).join(" · ");
  const rootFolders = testResult.root_folders?.length ?? 0;
  const qualityProfiles = testResult.quality_profiles?.length ?? 0;
  const metadataProfiles = testResult.metadata_profiles?.length ?? 0;
  const pluralize = (count: number, singular: string) =>
    `${count} ${singular}${count === 1 ? "" : "s"}`;
  const successSentence = hasProfileOptions
    ? `Connection test succeeded. ${summaryPrefix ? `${summaryPrefix} · ` : ""}${pluralize(rootFolders, "root folder")} · ${pluralize(qualityProfiles, "quality profile")} · ${pluralize(metadataProfiles, "metadata profile")}. Draft values were tested only; nothing was saved.`
    : null;
  return (
    <Alert
      variant={testResult.ok ? "success" : "error"}
      role={testResult.ok ? "status" : "alert"}
      className="flex gap-2"
    >
      {testResult.ok ? (
        <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
      ) : (
        <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
      )}
      <div className="space-y-1 text-sm">
        {testResult.ok ? (
          successSentence ? (
            <p className="font-medium">{successSentence}</p>
          ) : (
            <>
              <p className="font-medium">Connection test succeeded.</p>
              {showProjectMetadata && hasProject && (
                <p>
                  Project: {testResult.project_name}
                  {testResult.project_id != null
                    ? `${testResult.project_name ? " " : ""}(#${testResult.project_id})`
                    : ""}
                </p>
              )}
              {showProjectMetadata && testResult.resolve_status && (
                <p>
                  Resolve status: {testResult.resolve_status.name} (
                  {testResult.resolve_status.category})
                </p>
              )}
              <p className="text-xs">Draft values were tested only; nothing was saved.</p>
            </>
          )
        ) : (
          <>
            <p className="font-medium">Connection test failed.</p>
            {testResult.error_code && <p>Error code: {testResult.error_code}</p>}
            {testResult.error_message && <p>{testResult.error_message}</p>}
            {onRetry && (
              <div className="pt-1">
                <Button type="button" variant="secondary" onClick={onRetry} disabled={retrying}>
                  {retrying ? "Testing…" : "Retry test"}
                </Button>
              </div>
            )}
          </>
        )}
      </div>
    </Alert>
  );
}
