import { Badge, type Column, DataTable } from "@ui";
import { useMemo } from "react";
import type { IntegrationManagedTask, IntegrationStatusOption } from "../../../api/integrations";
import { useManagedTasks } from "../../../hooks/useIntegrations";
import { formatTimestamp, getErrorMessage } from "../../../lib/utils";

const TASK_STATE_TONES: Record<string, "success" | "danger" | "warning" | "neutral" | "info"> = {
  active: "success",
  resolved: "info",
  failed: "danger",
  operator_owned: "warning",
  closed_externally: "neutral",
  deleted_externally: "neutral",
  suppressed: "neutral",
  abandoned: "neutral",
};

function taskStateTone(state: string): "success" | "danger" | "warning" | "neutral" | "info" {
  return Object.hasOwn(TASK_STATE_TONES, state) ? TASK_STATE_TONES[state] : "neutral";
}

function statusLabel(task: IntegrationManagedTask, statuses: IntegrationStatusOption[]): string {
  if (task.last_status_id == null) return "—";
  const match = statuses.find((status) => status.id === task.last_status_id);
  if (match) return `${match.name} (#${task.last_status_id})`;
  if (task.last_status_category) {
    return `${task.last_status_category} (#${task.last_status_id})`;
  }
  return `#${task.last_status_id}`;
}

interface ManagedTasksSectionProps {
  integrationId: string;
  targetId: string;
  targetName: string;
  configured: boolean;
  statuses?: IntegrationStatusOption[];
}

export function ManagedTasksSection({
  integrationId,
  targetId,
  targetName,
  configured,
  statuses = [],
}: ManagedTasksSectionProps) {
  const { data, isLoading, error, refetch } = useManagedTasks(integrationId, targetId, {
    enabled: configured,
  });

  const columns: Column<IntegrationManagedTask>[] = useMemo(
    () => [
      {
        id: "artist_display",
        header: "Artist",
        sortable: true,
        cell: (task) => (
          <div>
            <div className="text-sm font-medium text-fg">{task.artist_display}</div>
            <div className="text-xs text-fg-subtle">{task.artist_key}</div>
          </div>
        ),
      },
      {
        id: "state",
        header: "State",
        sortable: true,
        cell: (task) => <Badge variant={taskStateTone(task.state)}>{task.state}</Badge>,
      },
      {
        id: "dispatch_task_id",
        header: "Dispatch task",
        sortable: true,
        cell: (task) => (
          <div className="text-xs">
            <div className="font-mono text-fg">#{task.dispatch_task_id}</div>
            {task.dispatch_task_key ? (
              <div className="text-fg-subtle">{task.dispatch_task_key}</div>
            ) : null}
          </div>
        ),
      },
      {
        id: "status",
        header: "Status",
        cell: (task) => <span className="text-xs">{statusLabel(task, statuses)}</span>,
      },
      {
        id: "listed_count",
        header: "Listed",
        sortable: true,
        cell: (task) => <span className="tabular-nums">{task.listed_count}</span>,
      },
      {
        id: "attempts",
        header: "Attempts",
        sortable: true,
        cell: (task) => <span className="tabular-nums">{task.attempts}</span>,
      },
      {
        id: "updated_at",
        header: "Updated",
        sortable: true,
        sortValue: (task) => task.updated_at ?? "",
        cell: (task) => (
          <span className="text-xs text-fg-muted whitespace-nowrap">
            {task.updated_at ? formatTimestamp(task.updated_at) : "—"}
          </span>
        ),
      },
    ],
    [statuses],
  );

  if (!configured) {
    return (
      <p className="text-xs text-fg-muted">
        Save this connection to load managed tasks for {targetName}.
      </p>
    );
  }

  return (
    <div className="space-y-2">
      <h4 className="text-sm font-semibold text-fg">Managed artist tasks</h4>
      <DataTable
        columns={columns}
        data={data}
        keyExtractor={(task) => task.id}
        loading={isLoading}
        error={error ? getErrorMessage(error, "Failed to load managed tasks") : undefined}
        onRetry={() => void refetch()}
        emptyMessage="No managed tasks yet."
        caption={`Managed artist tasks for ${targetName}`}
        pageSize={10}
        density="compact"
        renderCard={(task) => (
          <div className="space-y-1 px-4 py-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-sm font-medium text-fg">{task.artist_display}</span>
              <Badge variant={taskStateTone(task.state)}>{task.state}</Badge>
            </div>
            <p className="text-xs text-fg-muted">
              Dispatch task #{task.dispatch_task_id} · {task.listed_count} listed · {task.attempts}{" "}
              attempts
            </p>
          </div>
        )}
      />
    </div>
  );
}
