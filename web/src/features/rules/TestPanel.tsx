import { Button, Field, Input, Select } from "@ui";
import { AlertCircle, CheckCircle2, ListTree, Music, Play, XCircle } from "lucide-react";
import { TARGET_JELLYFIN, TARGET_PLEX } from "../../lib/constants";
import { MatchResultCard } from "./MatchResultCard";
import { TraceList } from "./TraceList";
import { TrackPickerPanel } from "./TrackPickerPanel";
import { useRuleTest } from "./useRuleTest";
import { useTrackPicker } from "./useTrackPicker";

interface TestPanelProps {
  ruleId: number | null;
}

export function TestPanel({ ruleId }: TestPanelProps) {
  const test = useRuleTest({ ruleId });
  const picker = useTrackPicker({ onSelect: test.applyTrack });

  return (
    <div className="border-t border-border bg-bg-muted flex-shrink-0 overflow-y-auto max-h-96">
      <div className="p-3">
        <div className="flex items-center justify-between mb-3">
          <div className="flex items-center gap-2">
            <ListTree size={14} className="text-fg-subtle" />
            <span className="text-xs font-semibold text-fg-muted uppercase tracking-wider">
              Test Track Matching
            </span>
            {test.hasResults && (
              <span
                className={`text-xs font-medium px-1.5 py-0.5 rounded-sm ${
                  test.matchedCount > 0
                    ? "bg-success-500/10 text-success-500 border border-success-500/20"
                    : "bg-danger-500/10 text-danger-500 border border-danger-500/20"
                }`}
              >
                {test.matchedCount}/{test.totalRules} matched
              </span>
            )}
          </div>
          <div className="flex items-center gap-2">
            {test.hasResults && (
              <Button variant="ghost" size="xs" onClick={test.handleClear}>
                Clear
              </Button>
            )}
          </div>
        </div>

        {/* Input form */}
        <div className="flex items-end gap-2">
          <Field id="test-title" label="Title *" className="flex-1">
            <Input
              type="text"
              value={test.title}
              onChange={(e) => test.setTitle(e.target.value)}
              onKeyDown={test.handleKeyDown}
              placeholder="Song title"
              disabled={test.loading}
            />
          </Field>
          <Field id="test-artist" label="Artist" className="flex-1">
            <Input
              type="text"
              value={test.artist}
              onChange={(e) => test.setArtist(e.target.value)}
              onKeyDown={test.handleKeyDown}
              placeholder="Artist name"
              disabled={test.loading}
            />
          </Field>
          <Field id="test-album" label="Album" className="flex-1">
            <Input
              type="text"
              value={test.album}
              onChange={(e) => test.setAlbum(e.target.value)}
              onKeyDown={test.handleKeyDown}
              placeholder="Album (optional)"
              disabled={test.loading}
            />
          </Field>
          <Field id="test-target" label="Target">
            <Select
              value={test.targetId}
              onChange={(e) => test.setTargetId(e.target.value)}
              disabled={test.loading}
            >
              <option value={TARGET_PLEX}>Plex</option>
              <option value={TARGET_JELLYFIN}>Jellyfin</option>
            </Select>
          </Field>
          <Button
            onClick={test.handleRun}
            disabled={test.loading || !test.title}
            loading={test.loading}
            size="sm"
            icon={<Play size={12} />}
          >
            {test.loading ? "Testing..." : "Run Test"}
          </Button>
        </div>

        {/* Pick from sync button */}
        <div className="mt-2">
          <Button
            variant="ghost"
            size="xs"
            icon={<Music size={12} />}
            onClick={() => void picker.openPicker()}
          >
            Pick from unmatched tracks
          </Button>
        </div>

        {picker.pickerOpen && (
          <TrackPickerPanel
            tracks={picker.pickerTracks}
            filteredTracks={picker.filteredPickerTracks}
            loading={picker.pickerLoading}
            error={picker.pickerError}
            search={picker.pickerSearch}
            onSearchChange={picker.setPickerSearch}
            onRefresh={() => void picker.fetchPickerTracks()}
            onClose={picker.closePicker}
            onSelect={picker.selectFromPicker}
          />
        )}

        {/* Error */}
        {test.error && (
          <div className="mt-3 flex items-start gap-2 p-2.5 rounded-sm bg-danger-500/10 border border-danger-500/30">
            <AlertCircle size={14} className="text-danger-500 mt-0.5 shrink-0" />
            <div className="text-xs text-danger-500">{test.error}</div>
          </div>
        )}

        {/* Results */}
        {test.hasResults && !test.error && test.result && (
          <div className="mt-3 space-y-2">
            {/* Summary */}
            <div className="flex items-center gap-3 text-xs text-fg-muted px-1">
              <span className="flex items-center gap-1">
                <CheckCircle2 size={12} className="text-success-500" />
                {test.matchedCount} matched
              </span>
              <span className="flex items-center gap-1">
                <XCircle size={12} className="text-danger-500" />
                {test.totalRules - test.matchedCount} unmatched
              </span>
              <span className="text-border-strong">|</span>
              <span>
                {test.totalRules} rule{test.totalRules !== 1 ? "s" : ""} tested
              </span>
            </div>

            {/* Match cards */}
            {test.result.matches && test.result.matches.length > 0 && (
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                {test.result.matches.map((match) => (
                  <MatchResultCard key={match.rule_id} match={match} />
                ))}
              </div>
            )}

            <TraceList
              traces={test.result.traces}
              expandedTraces={test.expandedTraces}
              expandedSteps={test.expandedSteps}
              onToggleTrace={test.toggleTrace}
              onToggleStep={test.toggleStep}
            />
          </div>
        )}
      </div>
    </div>
  );
}
