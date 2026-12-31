import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { ScheduledSync } from "../api/schedules";
import { emitUnauthorized } from "../lib/authEvents";

export type DashboardConnectionStatus =
  "connecting" | "connected" | "reconnecting" | "stale" | "error";

export interface DashboardSource {
  id: string;
  name: string;
}

interface DashboardSnapshotData {
  schedules: ScheduledSync[];
  sources: DashboardSource[];
  generated_at: string;
}

interface DashboardDeltaData {
  upserts: ScheduledSync[];
  deleted_ids: number[];
  generated_at: string;
}

interface DashboardHeartbeatData {
  server_time: string;
}

interface DashboardEnvelope<TType extends string, TData> {
  v: number;
  type: TType;
  topic: "dashboard";
  ts: string;
  data: TData;
}

type DashboardMessage =
  | DashboardEnvelope<"dashboard.snapshot", DashboardSnapshotData>
  | DashboardEnvelope<"dashboard.delta", DashboardDeltaData>
  | DashboardEnvelope<"dashboard.heartbeat", DashboardHeartbeatData>
  | DashboardEnvelope<string, Record<string, unknown>>;

export interface DashboardRealtimeState {
  schedules: ScheduledSync[];
  sources: DashboardSource[];
  generatedAt: string | null;
  status: DashboardConnectionStatus;
  error: string | null;
  lastMessageAt: Date | null;
  lastHeartbeatAt: Date | null;
}

export interface UseDashboardRealtimeResult extends DashboardRealtimeState {
  reconnect: () => void;
}

const WS_PATH = "/api/v1/ws/dashboard";
const HEARTBEAT_INTERVAL_MS = 30_000;
const HEARTBEAT_STALE_MS = HEARTBEAT_INTERVAL_MS * 2.5;
const HEARTBEAT_CHECK_INTERVAL_MS = 5_000;
const STABLE_CONNECTION_MS = 30_000;
const RECONNECT_MIN_MS = 1_000;
const RECONNECT_MAX_MS = 15_000;

const WS_CLOSE_UNAUTHORIZED = 4001;
const WS_CLOSE_BAD_ORIGIN = 4004;
const WS_CLOSE_SESSION_EXPIRED = 4005;

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isString(value: unknown): value is string {
  return typeof value === "string";
}

function isSource(value: unknown): value is DashboardSource {
  return isRecord(value) && isString(value.id) && isString(value.name);
}

function isSchedule(value: unknown): value is ScheduledSync {
  return (
    isRecord(value) &&
    typeof value.id === "number" &&
    isString(value.source) &&
    Array.isArray(value.target_ids) &&
    isString(value.source_url) &&
    isString(value.target_playlist_name) &&
    isString(value.schedule_interval) &&
    typeof value.is_active === "boolean"
  );
}

function isSnapshotData(value: unknown): value is DashboardSnapshotData {
  return (
    isRecord(value) &&
    Array.isArray(value.schedules) &&
    value.schedules.every(isSchedule) &&
    Array.isArray(value.sources) &&
    value.sources.every(isSource) &&
    isString(value.generated_at)
  );
}

function isDeltaData(value: unknown): value is DashboardDeltaData {
  return (
    isRecord(value) &&
    Array.isArray(value.upserts) &&
    value.upserts.every(isSchedule) &&
    Array.isArray(value.deleted_ids) &&
    value.deleted_ids.every((id) => typeof id === "number") &&
    isString(value.generated_at)
  );
}

function isHeartbeatData(value: unknown): value is DashboardHeartbeatData {
  return isRecord(value) && isString(value.server_time);
}

export function parseDashboardMessage(raw: string): DashboardMessage | null {
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return null;
  }
  if (!isRecord(parsed)) return null;
  if (parsed.v !== 1) return null;
  if (parsed.topic !== "dashboard") return null;
  if (!isString(parsed.type) || !isString(parsed.ts) || !isRecord(parsed.data)) return null;
  return parsed as unknown as DashboardMessage;
}

function sortSchedules(schedules: ScheduledSync[]): ScheduledSync[] {
  // Preserve server ordering (newest first) for unknown/new items by keeping
  // existing order when possible, but ensure deterministic id-based upsert.
  return [...schedules].sort((a, b) => {
    const aTime = a.created_at ?? "";
    const bTime = b.created_at ?? "";
    if (aTime !== bTime) return bTime.localeCompare(aTime);
    return b.id - a.id;
  });
}

export function applySnapshot(
  data: DashboardSnapshotData,
): Pick<DashboardRealtimeState, "schedules" | "sources" | "generatedAt"> {
  return {
    schedules: sortSchedules(data.schedules),
    sources: data.sources,
    generatedAt: data.generated_at,
  };
}

export function applyDelta(current: ScheduledSync[], data: DashboardDeltaData): ScheduledSync[] {
  const deleted = new Set(data.deleted_ids);
  const byId = new Map<number, ScheduledSync>();
  for (const schedule of current) {
    if (!deleted.has(schedule.id)) byId.set(schedule.id, schedule);
  }
  for (const schedule of data.upserts) {
    if (!deleted.has(schedule.id)) byId.set(schedule.id, schedule);
  }
  return sortSchedules([...byId.values()]);
}

export function getDashboardWebSocketUrl(
  locationLike: { protocol: string; host: string } = window.location,
): string {
  const protocol = locationLike.protocol === "https:" ? "wss:" : "ws:";
  return `${protocol}//${locationLike.host}${WS_PATH}`;
}

function closeReason(code: number): string {
  switch (code) {
    case WS_CLOSE_UNAUTHORIZED:
      return "Your session is no longer authorized. Sign in again to continue.";
    case WS_CLOSE_BAD_ORIGIN:
      return "The dashboard connection was rejected by the server origin policy.";
    case WS_CLOSE_SESSION_EXPIRED:
      return "Your session expired. Reconnect after signing in again.";
    case 1011:
      return "The dashboard connection fell behind and was reset. Reconnecting for a fresh snapshot.";
    default:
      return "The realtime dashboard connection was interrupted.";
  }
}

function isTerminalCloseCode(code: number): boolean {
  return (
    code === WS_CLOSE_UNAUTHORIZED ||
    code === WS_CLOSE_BAD_ORIGIN ||
    code === WS_CLOSE_SESSION_EXPIRED
  );
}

function isUnauthorizedCloseCode(code: number): boolean {
  return code === WS_CLOSE_UNAUTHORIZED || code === WS_CLOSE_SESSION_EXPIRED;
}

const EMPTY_SNAPSHOT: Pick<
  DashboardRealtimeState,
  "schedules" | "sources" | "generatedAt" | "lastMessageAt" | "lastHeartbeatAt"
> = {
  schedules: [],
  sources: [],
  generatedAt: null,
  lastMessageAt: null,
  lastHeartbeatAt: null,
};

export function useDashboardRealtime(): UseDashboardRealtimeResult {
  const [state, setState] = useState<DashboardRealtimeState>({
    schedules: [],
    sources: [],
    generatedAt: null,
    status: "connecting",
    error: null,
    lastMessageAt: null,
    lastHeartbeatAt: null,
  });

  const wsRef = useRef<WebSocket | null>(null);
  const reconnectTimerRef = useRef<number | null>(null);
  const heartbeatTimerRef = useRef<number | null>(null);
  const stableTimerRef = useRef<number | null>(null);
  const attemptRef = useRef(0);
  const unmountedRef = useRef(false);
  const lastMessageAtRef = useRef<number | null>(null);
  const manualReconnectRef = useRef<() => void>(() => {});

  useEffect(() => {
    unmountedRef.current = false;

    const clearReconnectTimer = () => {
      if (reconnectTimerRef.current !== null) {
        window.clearTimeout(reconnectTimerRef.current);
        reconnectTimerRef.current = null;
      }
    };

    const clearHeartbeatTimer = () => {
      if (heartbeatTimerRef.current !== null) {
        window.clearInterval(heartbeatTimerRef.current);
        heartbeatTimerRef.current = null;
      }
    };

    const clearStableTimer = () => {
      if (stableTimerRef.current !== null) {
        window.clearTimeout(stableTimerRef.current);
        stableTimerRef.current = null;
      }
    };

    const detachAndCloseSocket = () => {
      const socket = wsRef.current;
      wsRef.current = null;
      if (!socket) return;
      socket.onopen = null;
      socket.onmessage = null;
      socket.onerror = null;
      socket.onclose = null;
      try {
        if (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING) {
          socket.close();
        }
      } catch {
        // ignore close failures on an already-closed socket
      }
    };

    const triggerStaleReconnect = () => {
      const last = lastMessageAtRef.current;
      if (last === null) return;
      if (Date.now() - last <= HEARTBEAT_STALE_MS) return;
      // Discard the stale socket and resync from a fresh snapshot.
      clearHeartbeatTimer();
      clearStableTimer();
      detachAndCloseSocket();
      manualReconnectRef.current();
    };

    const startHeartbeatMonitor = () => {
      clearHeartbeatTimer();
      heartbeatTimerRef.current = window.setInterval(
        triggerStaleReconnect,
        HEARTBEAT_CHECK_INTERVAL_MS,
      );
    };

    const connect = () => {
      if (unmountedRef.current) return;
      clearReconnectTimer();
      clearHeartbeatTimer();
      clearStableTimer();
      detachAndCloseSocket();

      setState((prev) => ({
        ...prev,
        status: attemptRef.current === 0 ? "connecting" : "reconnecting",
        error: attemptRef.current === 0 ? null : prev.error,
      }));

      let socket: WebSocket;
      try {
        socket = new WebSocket(getDashboardWebSocketUrl());
      } catch {
        setState({
          ...EMPTY_SNAPSHOT,
          status: "error",
          error: "The browser could not open a dashboard WebSocket connection.",
        });
        return;
      }

      wsRef.current = socket;
      startHeartbeatMonitor();

      socket.onopen = () => {
        if (unmountedRef.current || wsRef.current !== socket) return;
        // An open socket is a liveness baseline even before the first frame.
        lastMessageAtRef.current = Date.now();
        clearStableTimer();
        // Do not reset the backoff counter here: only a snapshot or a
        // connection that stays up for the stable interval proves health.
        stableTimerRef.current = window.setTimeout(() => {
          if (unmountedRef.current || wsRef.current !== socket) return;
          attemptRef.current = 0;
          stableTimerRef.current = null;
        }, STABLE_CONNECTION_MS);
        setState((prev) => ({
          ...prev,
          status: "connected",
          error: null,
        }));
      };

      socket.onmessage = (event) => {
        if (unmountedRef.current || wsRef.current !== socket) return;
        if (typeof event.data !== "string") return;
        const message = parseDashboardMessage(event.data);
        if (!message) return;

        const now = new Date();
        lastMessageAtRef.current = now.getTime();
        if (message.type === "dashboard.heartbeat") {
          if (!isHeartbeatData(message.data)) return;
          setState((prev) => ({
            ...prev,
            status: "connected",
            error: null,
            lastMessageAt: now,
            lastHeartbeatAt: now,
          }));
          return;
        }

        if (message.type === "dashboard.snapshot") {
          if (!isSnapshotData(message.data)) return;
          const snapshot = applySnapshot(message.data);
          attemptRef.current = 0;
          clearStableTimer();
          setState({
            ...snapshot,
            status: "connected",
            error: null,
            lastMessageAt: now,
            lastHeartbeatAt: null,
          });
          return;
        }

        if (message.type === "dashboard.delta") {
          if (!isDeltaData(message.data)) return;
          const delta = message.data;
          setState((prev) => {
            // Deltas are authoritative only after a snapshot has established state.
            if (!prev.generatedAt) return prev;
            return {
              ...prev,
              schedules: applyDelta(prev.schedules, delta),
              generatedAt: delta.generated_at,
              status: "connected",
              error: null,
              lastMessageAt: now,
            };
          });
          return;
        }

        // Unknown future message types are ignored.
      };

      socket.onerror = () => {
        // onclose will handle reconnect/status; avoid noisy duplicate state.
      };

      socket.onclose = (event) => {
        if (unmountedRef.current || wsRef.current !== socket) return;
        clearHeartbeatTimer();
        clearStableTimer();
        wsRef.current = null;

        if (isUnauthorizedCloseCode(event.code)) {
          emitUnauthorized();
        }

        if (isTerminalCloseCode(event.code)) {
          lastMessageAtRef.current = null;
          setState({
            ...EMPTY_SNAPSHOT,
            status: "error",
            error: closeReason(event.code),
          });
          return;
        }

        const attempt = attemptRef.current;
        const delay = Math.min(RECONNECT_MAX_MS, RECONNECT_MIN_MS * 2 ** attempt);
        attemptRef.current = Math.min(attempt + 1, 8);
        // Discard local state and resync from a fresh snapshot on reconnect.
        lastMessageAtRef.current = null;
        setState({
          ...EMPTY_SNAPSHOT,
          status: "reconnecting",
          error: closeReason(event.code),
        });
        reconnectTimerRef.current = window.setTimeout(() => {
          reconnectTimerRef.current = null;
          connect();
        }, delay);
      };
    };

    manualReconnectRef.current = () => {
      attemptRef.current = 0;
      lastMessageAtRef.current = null;
      clearStableTimer();
      detachAndCloseSocket();
      setState({
        ...EMPTY_SNAPSHOT,
        status: "connecting",
        error: null,
      });
      connect();
    };

    connect();

    return () => {
      unmountedRef.current = true;
      clearReconnectTimer();
      clearHeartbeatTimer();
      clearStableTimer();
      detachAndCloseSocket();
    };
  }, []);

  const reconnect = useCallback(() => {
    manualReconnectRef.current();
  }, []);

  return useMemo(() => ({ ...state, reconnect }), [state, reconnect]);
}
