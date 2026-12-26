import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useAuditLogs } from "../hooks/useAuditLogs";
import { useScheduledSyncs } from "../hooks/useScheduledSyncs";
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
vi.mock("../hooks/useScheduledSyncs", () => ({ useScheduledSyncs: vi.fn() }));
vi.mock("../hooks/useAuditLogs", () => ({ useAuditLogs: vi.fn() }));

const useTargetsMock = vi.mocked(useTargets);
const useSourcesMock = vi.mocked(useSources);
const useScheduledSyncsMock = vi.mocked(useScheduledSyncs);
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

  it("Home surfaces the syncs load error with a retry that refetches", () => {
    const refetch = vi.fn(async () => {});
    useScheduledSyncsMock.mockReturnValue({
      syncs: [],
      loading: false,
      error: "Failed to load syncs",
      refreshing: false,
      refetch,
      createSync: vi.fn(),
      updateSync: vi.fn(),
      deleteSync: vi.fn(),
      triggerSyncNow: vi.fn(),
      bulkSyncNow: vi.fn(),
      bulkToggleActive: vi.fn(),
      bulkDelete: vi.fn(),
      lastUpdated: null,
    } as never);

    render(<HomePage />, { wrapper: Wrapper });

    expect(screen.getByText("Failed to load syncs")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /retry/i }));
    expect(refetch).toHaveBeenCalledWith(true);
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
