import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useAuditLogs } from "../hooks/useAuditLogs";
import { useDashboardRealtime } from "../hooks/useDashboardRealtime";
import { useSources } from "../hooks/useSources";
import { useTargets } from "../hooks/useTargets";
import { AuditLogPage } from "./AuditLog";
import { HomePage } from "./Home";
import { SourcesPage } from "./Sources";
import { TargetsPage } from "./Targets";

function Wrapper({ children }: { children: ReactNode }) {
  return (
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>
  );
}

vi.mock("../hooks/useTargets", () => ({ useTargets: vi.fn() }));
vi.mock("../hooks/useSources", () => ({ useSources: vi.fn() }));
vi.mock("../hooks/useDashboardRealtime", () => ({ useDashboardRealtime: vi.fn() }));
vi.mock("../hooks/useAuditLogs", () => ({ useAuditLogs: vi.fn() }));

const useTargetsMock = vi.mocked(useTargets);
const useSourcesMock = vi.mocked(useSources);
const useDashboardRealtimeMock = vi.mocked(useDashboardRealtime);
const useAuditLogsMock = vi.mocked(useAuditLogs);

describe("page error states (inline banner + retry)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("Targets surfaces the poll error with a retry that refreshes", () => {
    const refresh = vi.fn(async () => null);
    useTargetsMock.mockReturnValue({
      targets: [],
      values: {},
      original: {},
      loading: false,
      saving: false,
      configuredById: {},
      testingById: {},
      testResultById: {},
      setField: vi.fn(),
      discard: vi.fn(),
      testConnection: vi.fn(async () => {}),
      save: vi.fn(async () => {}),
      lastUpdated: null,
      error: "Failed to load settings",
      refresh,
    } as never);

    render(<TargetsPage />);

    expect(screen.getByText("Failed to load settings")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /retry/i }));
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it("Sources surfaces the poll error with a retry that refreshes", () => {
    const refresh = vi.fn(async () => null);
    useSourcesMock.mockReturnValue({
      values: {},
      original: {},
      authSet: false,
      loading: false,
      saving: false,
      testing: false,
      testResult: null,
      hasChanges: false,
      setField: vi.fn(),
      discard: vi.fn(),
      testAuth: vi.fn(async () => {}),
      save: vi.fn(async () => {}),
      lastUpdated: null,
      error: "Failed to load source settings",
      refresh,
    } as never);

    render(<SourcesPage />);

    expect(screen.getByText("Failed to load source settings")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /retry/i }));
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it("Home surfaces the realtime dashboard error with a retry that reconnects", () => {
    const reconnect = vi.fn();
    useDashboardRealtimeMock.mockReturnValue({
      schedules: [],
      sources: [],
      generatedAt: null,
      status: "error",
      error: "The realtime dashboard connection was interrupted.",
      lastMessageAt: null,
      lastHeartbeatAt: null,
      reconnect,
    } as never);

    render(<HomePage />, { wrapper: Wrapper });

    expect(
      screen.getByText("The realtime dashboard connection was interrupted."),
    ).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole("button", { name: /reconnect/i })[0]);
    expect(reconnect).toHaveBeenCalledTimes(1);
  });

  it("Audit Log surfaces the load error with a retry that refreshes", () => {
    const refresh = vi.fn(async () => {});
    useAuditLogsMock.mockReturnValue({
      logs: [],
      loading: false,
      total: 0,
      error: "Failed to load audit log",
      refresh,
      lastUpdated: null,
    } as never);

    render(
      <MemoryRouter>
        <AuditLogPage />
      </MemoryRouter>,
    );

    expect(screen.getByText("Failed to load audit log")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /retry/i }));
    expect(refresh).toHaveBeenCalledTimes(1);
  });
});
