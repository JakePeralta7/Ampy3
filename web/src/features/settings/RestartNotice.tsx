import { Alert } from "@ui";
import { RotateCw } from "lucide-react";

/** Human labels for saved keys that only apply after a process restart. */
export const RESTART_SETTING_LABELS: Record<string, string> = {
  history_retention_enabled: "History retention enabled",
  sync_run_retention_days: "Sync run retention days",
  audit_log_retention_days: "Audit log retention days",
  retention_batch_size: "Retention batch size",
  celery_worker_concurrency: "Worker concurrency",
  celery_log_level: "Log level",
  log_format: "Log format",
  db_pool_timeout_seconds: "Database pool timeout",
  db_statement_timeout_ms: "Database statement timeout",
};

// Retention knobs apply live in the API/scheduler process, but worker sweeps
// read them at worker startup; worker concurrency is consumed by the Celery
// worker process only.
const RETENTION_KEYS = new Set([
  "history_retention_enabled",
  "sync_run_retention_days",
  "audit_log_retention_days",
  "retention_batch_size",
]);
const WORKER_ONLY_KEYS = new Set([...RETENTION_KEYS, "celery_worker_concurrency"]);

interface RestartNoticeProps {
  keys: string[];
  className?: string;
}

/**
 * Accessible post-save notice rendered from the API's `restart_required`
 * metadata. It groups saved keys by the process that must restart:
 * - retention knobs apply live in the API/scheduler process, but Celery
 *   worker sweeps use the stored values only after the worker restarts;
 * - worker concurrency is applied when the Celery worker starts;
 * - log level/format and DB pool/statement timeouts are startup-bound in both
 *   the API and worker processes.
 */
export function RestartNotice({ keys, className = "" }: RestartNoticeProps) {
  if (keys.length === 0) return null;
  const labels = keys.map((key) => RESTART_SETTING_LABELS[key] ?? key);
  const needsApi = keys.some((key) => !WORKER_ONLY_KEYS.has(key));
  const hasRetention = keys.some((key) => RETENTION_KEYS.has(key));
  const hasStartupLoggingOrPool = keys.some(
    (key) =>
      key === "db_pool_timeout_seconds" ||
      key === "db_statement_timeout_ms" ||
      key === "celery_log_level" ||
      key === "log_format",
  );

  const instruction = needsApi
    ? `Restart the API and Celery worker processes to apply: ${labels.join(", ")}.`
    : `Restart the Celery worker to apply: ${labels.join(", ")}.`;

  return (
    <Alert variant="warning" role="status" className={`space-y-2 ${className}`}>
      <div className="flex gap-3">
        <RotateCw className="mt-0.5 h-5 w-5 shrink-0" aria-hidden="true" />
        <div className="space-y-1">
          <p className="font-medium">Restart required to apply changes</p>
          <p className="text-sm">{instruction}</p>
          {hasRetention && (
            <p className="text-xs">
              Retention settings apply in the API/scheduler process immediately; worker maintenance
              sweeps use the stored values after the Celery worker restarts.
            </p>
          )}
          {hasStartupLoggingOrPool && (
            <p className="text-xs">
              Log level, log format, and database pool/statement timeouts are read when the API and
              Celery worker processes start.
            </p>
          )}
          {keys.includes("celery_worker_concurrency") && (
            <p className="text-xs">
              Worker concurrency is applied when the Celery worker process starts.
            </p>
          )}
        </div>
      </div>
    </Alert>
  );
}
