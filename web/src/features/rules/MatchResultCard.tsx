import { AlertCircle, CheckCircle2, XCircle } from "lucide-react";
import type { TestMatchResult } from "../../api/rules";

interface MatchResultCardProps {
  match: TestMatchResult;
}

/** One rule's match verdict with the matched item summary. */
export function MatchResultCard({ match }: MatchResultCardProps) {
  return (
    <div
      className={`rounded-lg p-3 border ${
        match.matched
          ? "bg-success-500/5 border-success-500/30"
          : "bg-danger-500/5 border-danger-500/30"
      }`}
    >
      <div className="flex items-center justify-between mb-1.5">
        <span className="text-xs font-semibold text-fg truncate">{match.rule_name}</span>
        {match.matched ? (
          <span className="text-xs font-medium text-success-500 bg-success-500/10 px-1.5 py-0.5 rounded-sm flex items-center gap-1 shrink-0">
            <CheckCircle2 size={10} /> Matched
          </span>
        ) : (
          <span className="text-xs font-medium text-danger-500 bg-danger-500/10 px-1.5 py-0.5 rounded-sm flex items-center gap-1 shrink-0">
            <XCircle size={10} /> No match
          </span>
        )}
      </div>
      {match.error && (
        <div className="text-xs text-danger-500 mb-1.5 flex items-start gap-1">
          <AlertCircle size={10} className="mt-0.5 shrink-0" />
          <span>{match.error}</span>
        </div>
      )}
      {match.matched && match.result && (
        <div className="text-xs text-fg-muted space-y-0.5 bg-bg-surface/60 rounded-sm px-2 py-1.5">
          {match.result.title != null && (
            <div className="flex gap-2">
              <span className="font-medium text-fg-subtle w-10 shrink-0">Title</span>
              <span className="text-fg truncate">{String(match.result.title)}</span>
            </div>
          )}
          {match.result.artist_name != null && (
            <div className="flex gap-2">
              <span className="font-medium text-fg-subtle w-10 shrink-0">Artist</span>
              <span className="text-fg truncate">{String(match.result.artist_name)}</span>
            </div>
          )}
          {match.result.album_name != null && (
            <div className="flex gap-2">
              <span className="font-medium text-fg-subtle w-10 shrink-0">Album</span>
              <span className="text-fg truncate">{String(match.result.album_name)}</span>
            </div>
          )}
          {match.result.item_id != null && (
            <div className="flex gap-2">
              <span className="font-medium text-fg-subtle w-10 shrink-0">ID</span>
              <span className="font-mono text-fg truncate text-xs">
                {String(match.result.item_id)}
              </span>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
