import { Alert } from "@ui";
import { RotateCw } from "lucide-react";

/** Human labels for saved keys that only apply after a process restart. */
export const RESTART_SETTING_LABELS: Record<string, string> = {
  history_retention_enabled: "History retention enabled",
  sync_run_retention_days: "Sync run retention days",
  audit_log_retention_days: "Audit log retention days",
  retention_batch_size: "Retention batch size",
};

const WORKER_RESTART_KEYS = new Set(Object.keys(RESTART_SETTING_LABELS));

interface RestartNoticeProps {
  keys: string[];
  className?: string;
}

/**
 * Accessible post-save notice rendered from the API's `restart_required`
 * metadata. Retention settings are persisted and applied in the API
 * immediately, but Celery workers read them only at worker startup, so the
 * accurate instruction is a worker restart (not an API restart).
 */
export function RestartNotice({ keys, className = "" }: RestartNoticeProps) {
  if (keys.length === 0) return null;
  const labels = keys.map((key) => RESTART_SETTING_LABELS[key] ?? key);
  const workerOnly = keys.every((key) => WORKER_RESTART_KEYS.has(key));
  const instruction = workerOnly
    ? `Restart the Celery worker to apply: ${labels.join(", ")}.`
    : `Restart the affected Ampy3 processes to apply: ${labels.join(", ")}.`;

  return (
    <Alert variant="warning" role="status" className={`space-y-2 ${className}`}>
      <div className="flex gap-3">
        <RotateCw className="mt-0.5 h-5 w-5 shrink-0" aria-hidden="true" />
        <div className="space-y-1">
          <p className="font-medium">Restart required to apply changes</p>
          <p className="text-sm">{instruction}</p>
          {workerOnly && (
            <p className="text-xs">
              Retention settings apply in the API/scheduler process immediately; worker maintenance
              sweeps use the stored values after the Celery worker restarts.
            </p>
          )}
        </div>
      </div>
    </Alert>
  );
}
