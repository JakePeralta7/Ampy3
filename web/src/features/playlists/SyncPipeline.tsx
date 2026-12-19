import type { PipelineStatusResponse } from "../../api/syncs";
import { useSourceCatalog } from "../../contexts/SourceCatalogContext";
import { TARGET_JELLYFIN, TARGET_PLEX } from "../../lib/constants";
import { ICONS } from "../../lib/icons";
import { getSourceLabel } from "../../lib/presentation";
import { PipelineNode, type PipelineStatus } from "./PipelineNode";

const SOURCE_ICONS: Record<string, string> = {
  deezer: ICONS.deezer,
  youtube_music: ICONS.ytmusic,
};

const TARGET_ICONS: Record<string, string> = {
  [TARGET_PLEX]: ICONS.plex,
  [TARGET_JELLYFIN]: ICONS.jellyfin,
};

function toPipelineStatus(status: string): PipelineStatus {
  switch (status) {
    case "running":
    case "started":
      return "running";
    case "completed":
    case "success":
      return "success";
    case "failed":
    case "failure":
      return "failed";
    default:
      return "pending";
  }
}

function targetSubtitle(
  matched: number,
  failed: number,
  running: boolean,
  error?: string | null,
): string | undefined {
  if (running && matched === 0 && failed === 0) return "Matching tracks…";
  if (error) return error;
  return `${matched} matched${failed > 0 ? `, ${failed} failed` : ""}`;
}

interface SyncPipelineProps {
  pipeline: PipelineStatusResponse;
}

export function SyncPipeline({ pipeline }: SyncPipelineProps) {
  const sourceCatalog = useSourceCatalog();
  const sourceIcon = SOURCE_ICONS[pipeline.source] ?? ICONS.ytmusic;
  const sourceLabel = getSourceLabel(pipeline.source, sourceCatalog);

  return (
    <div className="space-y-2 py-1">
      <PipelineNode
        title={pipeline.orchestrator.label || `Fetch ${sourceLabel}`}
        subtitle={pipeline.orchestrator.detail ?? undefined}
        status={toPipelineStatus(pipeline.orchestrator.status)}
        icon={
          <img src={sourceIcon} alt={sourceLabel} width={16} height={16} className="shrink-0" />
        }
      />

      <div className="ml-3 pl-3 border-l border-border space-y-1.5">
        {pipeline.targets.length === 0 ? (
          <p className="text-xs text-fg-muted">Waiting for target tasks to start…</p>
        ) : (
          pipeline.targets.map((target) => (
            <PipelineNode
              key={target.run_id}
              title={target.target_id}
              subtitle={targetSubtitle(
                target.matched_count,
                target.failed_count,
                target.status === "running",
                target.error,
              )}
              status={toPipelineStatus(target.status)}
              icon={
                <img
                  src={TARGET_ICONS[target.target_id] ?? ICONS.plex}
                  alt={target.target_id}
                  width={16}
                  height={16}
                  className="shrink-0"
                />
              }
            />
          ))
        )}
      </div>
    </div>
  );
}
