import { QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createQueryClient } from "../api/query-client";
import { systemInfoAPI } from "../api/system";
import { useVersion } from "./useVersion";

vi.mock("../api/system", () => ({
  systemInfoAPI: { getVersion: vi.fn() },
}));

const getVersion = vi.mocked(systemInfoAPI.getVersion);

function createTestClient() {
  const client = createQueryClient();
  client.setDefaultOptions({
    queries: { staleTime: 30_000, refetchOnWindowFocus: false, retry: false },
    mutations: { retry: false },
  });
  return client;
}

const clientHolder: { current: ReturnType<typeof createTestClient> } = {
  current: createTestClient(),
};

function Wrapper({ children }: { children: ReactNode }) {
  return <QueryClientProvider client={clientHolder.current}>{children}</QueryClientProvider>;
}

function freshWrapper() {
  clientHolder.current = createTestClient();
  return Wrapper;
}

describe("useVersion (TanStack)", () => {
  beforeEach(() => {
    getVersion.mockReset();
  });

  it("exposes version and repository url on success", async () => {
    getVersion.mockResolvedValue({ version: "1.2.3", repository_url: "https://example.com/repo" });
    const { result } = renderHook(() => useVersion(), { wrapper: freshWrapper() });

    await waitFor(() => expect(result.current.version).toBe("1.2.3"));
    expect(result.current.repositoryUrl).toBe("https://example.com/repo");
    expect(getVersion).toHaveBeenCalledWith(expect.any(AbortSignal));
  });

  it("renders nothing on failure (silent one-shot contract)", async () => {
    getVersion.mockRejectedValue(new Error("down"));
    const { result } = renderHook(() => useVersion(), { wrapper: freshWrapper() });

    await waitFor(() => expect(getVersion).toHaveBeenCalled());
    expect(result.current.version).toBeNull();
    expect(result.current.repositoryUrl).toBeNull();
  });
});
