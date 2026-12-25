import { Alert } from "@ui";
import { AlertCircle, CheckCircle2 } from "lucide-react";
import type { IntegrationTestResponse } from "../../api/integrations";

interface ConnectionTestResultProps {
  testResult: IntegrationTestResponse;
  /** Show Dispatch-style project/resolve-status details (registered renderer). */
  showProjectMetadata?: boolean;
}

/** Draft connection-test outcome; nothing was persisted. */
export function ConnectionTestResult({
  testResult,
  showProjectMetadata = false,
}: ConnectionTestResultProps) {
  const hasProject = testResult.project_id != null || (testResult.project_name ?? "").trim() !== "";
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
        ) : (
          <>
            <p className="font-medium">Connection test failed.</p>
            {testResult.error_code && <p>Error code: {testResult.error_code}</p>}
            {testResult.error_message && <p>{testResult.error_message}</p>}
          </>
        )}
      </div>
    </Alert>
  );
}
