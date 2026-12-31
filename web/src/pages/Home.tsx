import { Badge, Card, Meter, PageLayout, StatCard } from "@ui";
import {
  Activity,
  AlertTriangle,
  CalendarClock,
  CheckCircle2,
  Clock,
  LayoutDashboard,
  ListMusic,
  Play,
  RefreshCw,
} from "lucide-react";
import { useMemo } from "react";
import type { ScheduledSync } from "../api/schedules";
import { ErrorBanner } from "../components/ui/ErrorBanner";
import { useDashboardRealtime } from "../hooks/useDashboardRealtime";
import { getIntervalLabel, getSourceLabel } from "../lib/presentation";
import { formatRelativeTime, formatTimestamp } from "../lib/utils";

type ConnectionTone = "success" | "warning" | "danger" | "neutral";

function connectionLabel(status: string): string {
  switch (status) {
    case "connected":
      return "Live";
    case "connecting":
      return "Connecting";
    case "reconnecting":
      return "Reconnecting";
    case "stale":
      return "Stale";
    case "error":
      return "Disconnected";
    default:
      return status;
  }
}

function connectionTone(status: string): ConnectionTone {
  switch (status) {
    case "connected":
      return "success";
    case "connecting":
    case "reconnecting":
    case "stale":
      return "warning";
    default:
      return "danger";
  }
}

export type ScheduleCategory = "running" | "errored" | "paused" | "active";

type ScheduleStatusInput = {
  is_active: boolean;
  status?: string | null;
  error_message?: string | null;
};

/**
 * Mutually exclusive dashboard status categories: every schedule lands in
 * exactly one bucket, so status visualizations never double-count an active
 * schedule that also has an error.
 */
export function classifySchedule(schedule: ScheduleStatusInput): ScheduleCategory {
  if (schedule.status === "running") return "running";
  if (schedule.error_message) return "errored";
  if (!schedule.is_active) return "paused";
  return "active";
}

export function summarizeScheduleCategories(
  schedules: readonly ScheduleStatusInput[],
): Record<ScheduleCategory, number> {
  const counts: Record<ScheduleCategory, number> = {
    running: 0,
    errored: 0,
    paused: 0,
    active: 0,
  };
  for (const schedule of schedules) {
    counts[classifySchedule(schedule)] += 1;
  }
  return counts;
}

function scheduleStatusLabel(schedule: ScheduleStatusInput): string {
  switch (classifySchedule(schedule)) {
    case "running":
      return "Running";
    case "errored":
      return "Error";
    case "paused":
      return "Paused";
    case "active":
      return "Active";
  }
}

export function parseScheduleTimestamp(value: string | null | undefined): number | null {
  if (!value) return null;
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : null;
}

export function formatScheduleNextSync(
  value: string | null | undefined,
  now: number = Date.now(),
): string {
  const parsed = parseScheduleTimestamp(value);
  if (parsed === null) return "N/A";
  if (parsed < now) return "Overdue";
  const diffMs = parsed - now;
  const totalMinutes = Math.round(diffMs / 60_000);
  if (totalMinutes < 60) return `in ${totalMinutes}m`;
  const hours = Math.floor(totalMinutes / 60);
  if (hours < 24) {
    const minutes = totalMinutes % 60;
    return minutes > 0 ? `in ${hours}h ${minutes}m` : `in ${hours}h`;
  }
  return `in ${Math.floor(hours / 24)}d`;
}

export interface UpcomingScheduleEntry {
  schedule: ScheduledSync;
  nextSyncAt: number;
}

/** Active schedules with a valid parsed next_sync_at, earliest first. */
export function selectUpcomingSchedules(
  schedules: readonly ScheduledSync[],
): UpcomingScheduleEntry[] {
  return schedules
    .map((schedule) => ({
      schedule,
      nextSyncAt: parseScheduleTimestamp(schedule.next_sync_at),
    }))
    .filter(
      (entry): entry is UpcomingScheduleEntry =>
        entry.schedule.is_active && entry.nextSyncAt !== null,
    )
    .sort((a, b) => a.nextSyncAt - b.nextSyncAt || a.schedule.id - b.schedule.id);
}

function scheduleStatusTone(label: string): "info" | "success" | "warning" | "danger" | "neutral" {
  switch (label) {
    case "Running":
      return "info";
    case "Active":
      return "success";
    case "Paused":
      return "neutral";
    case "Error":
      return "danger";
    default:
      return "neutral";
  }
}

function percent(value: number, total: number): number {
  if (total <= 0) return 0;
  return Math.round((value / total) * 100);
}

function StatusDonut({ counts }: { counts: Record<ScheduleCategory, number> }) {
  const total = counts.running + counts.active + counts.paused + counts.errored;
  const segments = [
    { label: "Running", value: counts.running, color: "hsl(var(--accent-500))" },
    { label: "Healthy active", value: counts.active, color: "hsl(var(--success-500))" },
    { label: "Paused", value: counts.paused, color: "hsl(var(--warning-500))" },
    { label: "Errors", value: counts.errored, color: "hsl(var(--danger-500))" },
  ].filter((segment) => segment.value > 0);

  const radius = 54;
  const circumference = 2 * Math.PI * radius;
  let offset = 0;

  return (
    <div className="flex flex-col items-center gap-4 sm:flex-row sm:items-start">
      <div className="relative h-36 w-36 shrink-0">
        <svg
          viewBox="0 0 120 120"
          className="h-36 w-36 -rotate-90"
          role="img"
          aria-label={`Schedule status distribution: ${total} schedules`}
        >
          <circle
            cx="60"
            cy="60"
            r={radius}
            fill="none"
            stroke="hsl(var(--bg-inset))"
            strokeWidth="12"
          />
          {total > 0 ? (
            segments.map((segment) => {
              const dash = (segment.value / total) * circumference;
              const circle = (
                <circle
                  key={segment.label}
                  cx="60"
                  cy="60"
                  r={radius}
                  fill="none"
                  stroke={segment.color}
                  strokeWidth="12"
                  strokeDasharray={`${dash} ${circumference - dash}`}
                  strokeDashoffset={-offset}
                  strokeLinecap={dash > 0 ? "butt" : "round"}
                />
              );
              offset += dash;
              return circle;
            })
          ) : (
            <circle
              cx="60"
              cy="60"
              r={radius}
              fill="none"
              stroke="hsl(var(--border-default))"
              strokeWidth="12"
              strokeDasharray={`8 ${circumference - 8}`}
            />
          )}
        </svg>
        <div className="absolute inset-0 flex flex-col items-center justify-center">
          <span className="text-2xl font-semibold text-fg">{total}</span>
          <span className="text-xs text-fg-muted">schedules</span>
        </div>
      </div>

      <div className="grid w-full grid-cols-2 gap-3 sm:grid-cols-1">
        {[
          { label: "Running", value: counts.running, color: "bg-accent-500" },
          { label: "Healthy active", value: counts.active, color: "bg-success-500" },
          { label: "Paused", value: counts.paused, color: "bg-warning-500" },
          { label: "Errors", value: counts.errored, color: "bg-danger-500" },
        ].map((item) => (
          <div
            key={item.label}
            className="flex items-center justify-between gap-3 rounded-md border border-border bg-bg-muted/40 px-3 py-2"
          >
            <div className="flex items-center gap-2 min-w-0">
              <span className={`h-2.5 w-2.5 rounded-full ${item.color}`} aria-hidden="true" />
              <span className="text-sm text-fg-muted truncate">{item.label}</span>
            </div>
            <span className="text-sm font-medium text-fg">{item.value}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

export function HomePage() {
  const {
    schedules,
    sources,
    generatedAt,
    status,
    error,
    lastMessageAt,
    lastHeartbeatAt,
    reconnect,
  } = useDashboardRealtime();

  const stats = useMemo(() => {
    const now = Date.now();
    const categories = summarizeScheduleCategories(schedules);
    const active = schedules.filter((s) => s.is_active).length;
    const withErrors = schedules.filter((s) => s.error_message);
    const errored = withErrors.length;
    const lastSynced = schedules
      .map((s) => parseScheduleTimestamp(s.last_synced_at))
      .filter((t): t is number => t !== null)
      .sort((a, b) => a - b)
      .pop();
    const upcomingEntries = selectUpcomingSchedules(schedules);
    const nextUpcoming = upcomingEntries[0];

    const sourceCounts = schedules.reduce<Record<string, number>>((acc, s) => {
      const label = getSourceLabel(s.source, sources);
      acc[label] = (Object.hasOwn(acc, label) ? acc[label] : 0) + 1;
      return acc;
    }, {});
    const sourceEntries = Object.entries(sourceCounts).sort(
      (a, b) => b[1] - a[1] || a[0].localeCompare(b[0]),
    );

    const upcoming = upcomingEntries.slice(0, 6).map((entry) => entry.schedule);

    const attention = [...schedules]
      .filter((s) => s.error_message || s.status === "running")
      .sort((a, b) => {
        const aRank = a.status === "running" ? 0 : 1;
        const bRank = b.status === "running" ? 0 : 1;
        if (aRank !== bRank) return aRank - bRank;
        return (b.updated_at ?? "").localeCompare(a.updated_at ?? "");
      })
      .slice(0, 6);

    return {
      total: schedules.length,
      active,
      running: categories.running,
      errored,
      categories,
      withErrors,
      lastSyncTime: formatRelativeTime(
        lastSynced !== undefined ? new Date(lastSynced).toISOString() : null,
      ),
      nextSyncTime: nextUpcoming
        ? formatScheduleNextSync(nextUpcoming.schedule.next_sync_at, now)
        : "N/A",
      sourceEntries,
      upcoming,
      attention,
    };
  }, [schedules, sources]);

  const hasSnapshot = generatedAt !== null;
  const statusText = connectionLabel(status);
  const statusBadgeTone = connectionTone(status);
  const isLive = status === "connected";

  return (
    <PageLayout
      title="Dashboard"
      icon={<LayoutDashboard size={28} className="text-fg-muted" />}
      actions={
        <div className="flex flex-wrap items-center gap-2">
          <output
            aria-live="polite"
            className="inline-flex items-center gap-2 rounded-full border border-border bg-bg-surface px-3 py-1.5 text-sm text-fg"
            title={
              lastHeartbeatAt
                ? `Last heartbeat: ${formatTimestamp(lastHeartbeatAt.toISOString())}`
                : lastMessageAt
                  ? `Last update: ${formatTimestamp(lastMessageAt.toISOString())}`
                  : "Waiting for realtime connection"
            }
          >
            <span className="relative flex h-2.5 w-2.5" aria-hidden="true">
              {isLive && (
                <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-success-500/60 motion-reduce:hidden" />
              )}
              <span
                className={`relative inline-flex h-2.5 w-2.5 rounded-full ${
                  statusBadgeTone === "success"
                    ? "bg-success-500"
                    : statusBadgeTone === "warning"
                      ? "bg-warning-500"
                      : "bg-danger-500"
                }`}
              />
            </span>
            <span className="font-medium">{statusText}</span>
            <span className="hidden text-fg-muted sm:inline">dashboard feed</span>
          </output>
          {status !== "connected" && (
            <button
              type="button"
              onClick={reconnect}
              className="focus-ring inline-flex items-center gap-2 rounded-md border border-border bg-bg-surface px-3 py-1.5 text-sm text-fg hover:bg-bg-muted"
            >
              <RefreshCw className="h-4 w-4" aria-hidden="true" />
              Reconnect
            </button>
          )}
        </div>
      }
    >
      <div className="space-y-6">
        {error && (
          <ErrorBanner
            error={error}
            onRetry={status === "error" || status === "stale" ? reconnect : undefined}
          />
        )}

        {!hasSnapshot ? (
          <Card variant="bordered">
            <div className="flex flex-col items-center justify-center gap-3 py-12 text-center">
              <div className="rounded-full bg-accent-50 p-3 text-accent-700">
                <Activity className="h-6 w-6" aria-hidden="true" />
              </div>
              <div>
                <p className="text-base font-medium text-fg">
                  {status === "error"
                    ? "Dashboard unavailable"
                    : "Waiting for live dashboard snapshot"}
                </p>
                <p className="mt-1 text-sm text-fg-muted max-w-md">
                  {status === "error"
                    ? "The realtime dashboard could not establish a live connection. Check the connection status above."
                    : "Connecting to the realtime dashboard feed. Schedule and source data will appear as soon as the first snapshot arrives."}
                </p>
              </div>
            </div>
          </Card>
        ) : (
          <>
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
              <Card variant="bordered">
                <StatCard
                  icon={<ListMusic className="h-5 w-5" />}
                  iconClassName="bg-accent-50 text-accent-700"
                  label="Total schedules"
                >
                  {stats.total}
                </StatCard>
              </Card>
              <Card variant="bordered">
                <StatCard
                  icon={<Play className="h-5 w-5" />}
                  iconClassName="bg-success-500/10 text-success-500"
                  label="Active"
                >
                  {stats.active}
                </StatCard>
              </Card>
              <Card variant="bordered">
                <StatCard
                  icon={<Activity className="h-5 w-5" />}
                  iconClassName="bg-accent-50 text-accent-700"
                  label="Running now"
                >
                  {stats.running}
                </StatCard>
              </Card>
              <Card variant="bordered">
                <StatCard
                  icon={<AlertTriangle className="h-5 w-5" />}
                  iconClassName="bg-danger-500/10 text-danger-500"
                  label="Needs attention"
                >
                  {stats.errored}
                </StatCard>
              </Card>
            </div>

            <div className="grid grid-cols-1 gap-4 xl:grid-cols-3">
              <Card variant="bordered" className="xl:col-span-1">
                <div className="space-y-4">
                  <div className="flex items-center justify-between gap-3">
                    <div>
                      <h2 className="text-section-title text-fg">Status overview</h2>
                      <p className="text-sm text-fg-muted">
                        Live schedule health from the realtime feed.
                      </p>
                    </div>
                    <Badge
                      variant={
                        statusBadgeTone === "danger"
                          ? "danger"
                          : statusBadgeTone === "warning"
                            ? "warning"
                            : statusBadgeTone === "success"
                              ? "success"
                              : "neutral"
                      }
                    >
                      {statusText}
                    </Badge>
                  </div>
                  <StatusDonut counts={stats.categories} />
                </div>
              </Card>

              <Card variant="bordered" className="xl:col-span-2">
                <div className="space-y-5">
                  <div className="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
                    <div>
                      <h2 className="text-section-title text-fg">Sync pulse</h2>
                      <p className="text-sm text-fg-muted">
                        Current source mix and recent sync timing.
                      </p>
                    </div>
                    <div className="text-xs text-fg-muted">
                      {generatedAt ? (
                        <span>Snapshot updated {formatTimestamp(generatedAt)}</span>
                      ) : null}
                    </div>
                  </div>

                  <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
                    <div className="rounded-lg border border-border bg-bg-muted/30 p-4">
                      <div className="flex items-center gap-2 text-fg-muted">
                        <Clock className="h-4 w-4" aria-hidden="true" />
                        <span className="text-sm">Last sync</span>
                      </div>
                      <p className="mt-2 text-lg font-semibold text-fg">{stats.lastSyncTime}</p>
                    </div>
                    <div className="rounded-lg border border-border bg-bg-muted/30 p-4">
                      <div className="flex items-center gap-2 text-fg-muted">
                        <CalendarClock className="h-4 w-4" aria-hidden="true" />
                        <span className="text-sm">Next sync</span>
                      </div>
                      <p className="mt-2 text-lg font-semibold text-fg">{stats.nextSyncTime}</p>
                    </div>
                    <div className="rounded-lg border border-border bg-bg-muted/30 p-4">
                      <div className="flex items-center gap-2 text-fg-muted">
                        <CheckCircle2 className="h-4 w-4" aria-hidden="true" />
                        <span className="text-sm">Healthy schedules</span>
                      </div>
                      <p className="mt-2 text-lg font-semibold text-fg">
                        {stats.categories.active + stats.categories.running}
                      </p>
                    </div>
                  </div>

                  <div>
                    <div className="mb-2 flex items-center justify-between gap-3">
                      <p className="text-sm font-medium text-fg">Active coverage</p>
                      <p className="text-sm text-fg-muted">
                        {percent(stats.active, stats.total)}% active
                      </p>
                    </div>
                    <Meter
                      value={stats.active}
                      max={Math.max(stats.total, 1)}
                      tone={stats.errored > 0 ? "warning" : "success"}
                      aria-label="Active schedules coverage"
                    />
                  </div>

                  <div>
                    <div className="mb-3 flex items-center justify-between gap-3">
                      <p className="text-sm font-medium text-fg">Sources</p>
                      <p className="text-sm text-fg-muted">{stats.sourceEntries.length} in use</p>
                    </div>
                    {stats.sourceEntries.length > 0 ? (
                      <div className="space-y-3">
                        {stats.sourceEntries.map(([source, count]) => (
                          <div key={source} className="space-y-1.5">
                            <div className="flex items-center justify-between gap-3 text-sm">
                              <span className="text-fg">{source}</span>
                              <span className="text-fg-muted">
                                {count} schedule{count === 1 ? "" : "s"}
                              </span>
                            </div>
                            <Meter
                              value={count}
                              max={Math.max(stats.total, 1)}
                              tone="info"
                              aria-label={`${source} schedule share`}
                            />
                          </div>
                        ))}
                      </div>
                    ) : (
                      <div className="rounded-lg border border-dashed border-border px-4 py-6 text-sm text-fg-muted">
                        No schedules yet. Create a sync to see source distribution and live activity
                        here.
                      </div>
                    )}
                  </div>
                </div>
              </Card>
            </div>

            <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
              <Card variant="bordered">
                <div className="space-y-4">
                  <div>
                    <h2 className="text-section-title text-fg">Upcoming schedules</h2>
                    <p className="text-sm text-fg-muted">
                      Next active runs, ordered by upcoming sync time.
                    </p>
                  </div>
                  {stats.upcoming.length > 0 ? (
                    <ul className="space-y-3">
                      {stats.upcoming.map((schedule) => {
                        const label = scheduleStatusLabel(schedule);
                        return (
                          <li
                            key={schedule.id}
                            className="rounded-lg border border-border bg-bg-muted/20 p-3"
                          >
                            <div className="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
                              <div className="min-w-0">
                                <div className="flex flex-wrap items-center gap-2">
                                  <p className="font-medium text-fg truncate">
                                    {schedule.target_playlist_name}
                                  </p>
                                  <Badge variant={scheduleStatusTone(label)}>{label}</Badge>
                                </div>
                                <p className="mt-1 text-sm text-fg-muted">
                                  {getSourceLabel(schedule.source, sources)} ·{" "}
                                  {getIntervalLabel(schedule.schedule_interval)}
                                </p>
                              </div>
                              <div className="text-left sm:text-right shrink-0">
                                <p className="text-sm font-medium text-fg">
                                  {formatScheduleNextSync(schedule.next_sync_at)}
                                </p>
                                <p className="text-xs text-fg-muted">
                                  {schedule.next_sync_at
                                    ? formatTimestamp(schedule.next_sync_at)
                                    : "No next run"}
                                </p>
                              </div>
                            </div>
                          </li>
                        );
                      })}
                    </ul>
                  ) : (
                    <div className="rounded-lg border border-dashed border-border px-4 py-8 text-center text-sm text-fg-muted">
                      No active upcoming schedules.
                    </div>
                  )}
                </div>
              </Card>

              <Card variant="bordered">
                <div className="space-y-4">
                  <div>
                    <h2 className="text-section-title text-fg">Attention & activity</h2>
                    <p className="text-sm text-fg-muted">
                      Running syncs and schedules that need attention.
                    </p>
                  </div>
                  {stats.attention.length > 0 ? (
                    <ul className="space-y-3">
                      {stats.attention.map((schedule) => {
                        const label = scheduleStatusLabel(schedule);
                        return (
                          <li
                            key={schedule.id}
                            className="rounded-lg border border-border bg-bg-muted/20 p-3"
                          >
                            <div className="flex items-start justify-between gap-3">
                              <div className="min-w-0">
                                <div className="flex flex-wrap items-center gap-2">
                                  <p className="font-medium text-fg truncate">
                                    {schedule.target_playlist_name}
                                  </p>
                                  <Badge variant={scheduleStatusTone(label)}>{label}</Badge>
                                </div>
                                <p className="mt-1 text-sm text-fg-muted">
                                  {getSourceLabel(schedule.source, sources)}
                                  {schedule.last_synced_at
                                    ? ` · last synced ${formatRelativeTime(schedule.last_synced_at)}`
                                    : " · never synced"}
                                </p>
                                {schedule.error_message && (
                                  <p className="mt-2 text-sm text-danger-700 break-words">
                                    {schedule.error_message}
                                  </p>
                                )}
                              </div>
                              <div className="shrink-0 text-fg-muted">
                                {label === "Running" ? (
                                  <RefreshCw className="h-4 w-4" aria-hidden="true" />
                                ) : (
                                  <AlertTriangle
                                    className="h-4 w-4 text-danger-500"
                                    aria-hidden="true"
                                  />
                                )}
                              </div>
                            </div>
                          </li>
                        );
                      })}
                    </ul>
                  ) : (
                    <div className="rounded-lg border border-dashed border-border px-4 py-8 text-center">
                      <div className="mx-auto mb-3 flex h-10 w-10 items-center justify-center rounded-full bg-success-500/10 text-success-500">
                        <CheckCircle2 className="h-5 w-5" aria-hidden="true" />
                      </div>
                      <p className="text-sm font-medium text-fg">Everything looks healthy</p>
                      <p className="mt-1 text-sm text-fg-muted">
                        No running or errored schedules right now.
                      </p>
                    </div>
                  )}
                </div>
              </Card>
            </div>

            <Card variant="bordered">
              <div className="space-y-4">
                <div className="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
                  <div>
                    <h2 className="text-section-title text-fg">All schedules</h2>
                    <p className="text-sm text-fg-muted">
                      Live schedule inventory. Updates arrive over WebSocket — no polling.
                    </p>
                  </div>
                  <div className="text-xs text-fg-muted">
                    {lastMessageAt ? (
                      <span>Last update {formatRelativeTime(lastMessageAt.toISOString())}</span>
                    ) : (
                      <span>Awaiting updates</span>
                    )}
                  </div>
                </div>

                {schedules.length > 0 ? (
                  <div className="overflow-x-auto">
                    <table className="min-w-full text-sm">
                      <thead>
                        <tr className="border-b border-border text-left text-fg-muted">
                          <th className="py-2 pr-4 font-medium">Playlist</th>
                          <th className="py-2 pr-4 font-medium">Source</th>
                          <th className="py-2 pr-4 font-medium">Interval</th>
                          <th className="py-2 pr-4 font-medium">Status</th>
                          <th className="py-2 pr-4 font-medium">Last sync</th>
                          <th className="py-2 font-medium">Next sync</th>
                        </tr>
                      </thead>
                      <tbody>
                        {[...schedules]
                          .sort((a, b) => {
                            const rank = (s: typeof a) =>
                              s.status === "running"
                                ? 0
                                : s.error_message
                                  ? 1
                                  : s.is_active
                                    ? 2
                                    : 3;
                            const dr = rank(a) - rank(b);
                            if (dr !== 0) return dr;
                            return a.target_playlist_name.localeCompare(b.target_playlist_name);
                          })
                          .map((schedule) => {
                            const label = scheduleStatusLabel(schedule);
                            return (
                              <tr
                                key={schedule.id}
                                className="border-b border-border/60 last:border-0 align-top"
                              >
                                <td className="py-3 pr-4">
                                  <div className="font-medium text-fg">
                                    {schedule.target_playlist_name}
                                  </div>
                                  {schedule.error_message ? (
                                    <div className="mt-1 text-xs text-danger-700 max-w-md break-words">
                                      {schedule.error_message}
                                    </div>
                                  ) : null}
                                </td>
                                <td className="py-3 pr-4 text-fg-muted">
                                  {getSourceLabel(schedule.source, sources)}
                                </td>
                                <td className="py-3 pr-4 text-fg-muted capitalize">
                                  {getIntervalLabel(schedule.schedule_interval)}
                                </td>
                                <td className="py-3 pr-4">
                                  <Badge variant={scheduleStatusTone(label)}>{label}</Badge>
                                </td>
                                <td className="py-3 pr-4 text-fg-muted">
                                  {formatRelativeTime(schedule.last_synced_at ?? null)}
                                </td>
                                <td className="py-3 text-fg-muted">
                                  {schedule.is_active
                                    ? formatScheduleNextSync(schedule.next_sync_at)
                                    : "Paused"}
                                </td>
                              </tr>
                            );
                          })}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <div className="rounded-lg border border-dashed border-border px-4 py-8 text-center">
                    <p className="text-sm font-medium text-fg">No schedules yet</p>
                    <p className="mt-1 text-sm text-fg-muted">
                      When you create scheduled syncs, they will appear here instantly through the
                      live dashboard feed.
                    </p>
                  </div>
                )}
              </div>
            </Card>
          </>
        )}
      </div>
    </PageLayout>
  );
}
