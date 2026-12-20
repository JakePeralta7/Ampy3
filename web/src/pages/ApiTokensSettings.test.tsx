import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  useApiTokens,
  useCreateApiToken,
  useRevokeApiToken,
  useRotateApiToken,
} from "../hooks/useApiTokens";
import { ApiTokensSettingsPage } from "./ApiTokensSettings";

vi.mock("../hooks/useApiTokens", () => ({
  useApiTokens: vi.fn(),
  useCreateApiToken: vi.fn(),
  useRotateApiToken: vi.fn(),
  useRevokeApiToken: vi.fn(),
}));

const NOW = "2026-12-20T12:00:00Z";
const TOKEN = {
  id: 1,
  name: "cli",
  scopes: ["read"],
  last_used_at: null,
  expires_at: "2027-03-20T12:00:00Z",
  revoked_at: null,
  created_at: NOW,
  age_days: 0,
  days_until_expiry: 90,
  rotation_due: false,
  rotation_reasons: [],
};

const createMock = vi.fn();
const rotateMock = vi.fn();
const revokeMock = vi.fn();

function mockHooks({
  tokens = [TOKEN],
  listError = null,
}: {
  tokens?: (typeof TOKEN)[];
  listError?: Error | null;
} = {}) {
  vi.mocked(useApiTokens).mockReturnValue({
    data: listError ? undefined : tokens,
    isLoading: false,
    isError: Boolean(listError),
    error: listError,
  } as never);
  vi.mocked(useCreateApiToken).mockReturnValue({
    mutateAsync: createMock,
    isPending: false,
  } as never);
  vi.mocked(useRotateApiToken).mockReturnValue({
    mutateAsync: rotateMock,
    isPending: false,
  } as never);
  vi.mocked(useRevokeApiToken).mockReturnValue({
    mutateAsync: revokeMock,
    isPending: false,
  } as never);
}

describe("ApiTokensSettings", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockHooks();
  });

  it("creates a token and reveals the plaintext exactly once", async () => {
    createMock.mockResolvedValue({
      id: 2,
      name: "ci",
      token: "amp_one_time_secret",
      scopes: ["write"],
      expires_at: "2027-03-20T12:00:00Z",
      created_at: NOW,
    });
    render(<ApiTokensSettingsPage />);

    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "ci" } });
    fireEvent.click(screen.getByRole("button", { name: /create token/i }));

    expect(await screen.findByText("amp_one_time_secret")).toBeInTheDocument();
    expect(createMock).toHaveBeenCalledWith(
      expect.objectContaining({ name: "ci", scopes: ["read"] }),
    );

    fireEvent.click(screen.getByRole("button", { name: /dismiss/i }));
    expect(screen.queryByText("amp_one_time_secret")).not.toBeInTheDocument();
  });

  it("revokes a token after confirmation", async () => {
    revokeMock.mockResolvedValue(undefined);
    render(<ApiTokensSettingsPage />);

    fireEvent.click(screen.getByRole("button", { name: "Revoke" }));
    expect(await screen.findByText("Revoke API token?")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Revoke token" }));

    await waitFor(() => expect(revokeMock).toHaveBeenCalledWith(1));
  });

  it("shows creation errors", async () => {
    createMock.mockRejectedValue(new Error("name already taken"));
    render(<ApiTokensSettingsPage />);

    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "ci" } });
    fireEvent.click(screen.getByRole("button", { name: /create token/i }));

    expect(await screen.findByText("name already taken")).toBeInTheDocument();
  });

  it("surfaces a list load error", () => {
    mockHooks({ listError: new Error("load failed") });
    render(<ApiTokensSettingsPage />);
    expect(screen.getByText("load failed")).toBeInTheDocument();
  });
});
