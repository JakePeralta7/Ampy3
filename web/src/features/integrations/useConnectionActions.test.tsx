import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { makeApiError } from "../../test/apiError";
import {
  DISPATCH_INTEGRATION,
  makeConnection,
  makeTestResponse,
} from "../../test/integrations-api";
import { DISPATCH_CONNECTION_MESSAGES } from "./dispatch/connectionPresentation";
import { type ConnectionActionMessages, useConnectionActions } from "./useConnectionActions";
import { useConnectionDraft } from "./useConnectionDraft";

const { mutationsMock } = vi.hoisted(() => ({
  mutationsMock: {
    save: { mutateAsync: vi.fn() },
    test: { mutateAsync: vi.fn() },
    push: { mutateAsync: vi.fn() },
    retry: { mutateAsync: vi.fn() },
    disconnect: { mutateAsync: vi.fn() },
  },
}));

vi.mock("../../hooks/useIntegrations", () => ({
  useIntegrationConnectionMutations: () => mutationsMock,
}));

const fields = DISPATCH_INTEGRATION.config_fields;

function renderActions({
  connection = makeConnection(),
  onReload,
  messages = DISPATCH_CONNECTION_MESSAGES,
}: {
  connection?: ReturnType<typeof makeConnection>;
  onReload?: () => Promise<unknown>;
  messages?: ConnectionActionMessages | null;
} = {}) {
  return renderHook(() => {
    const draft = useConnectionDraft({ connection, fields });
    const actions = useConnectionActions({
      integrationId: "dispatch",
      connection,
      draft,
      onReload,
      messages: messages ?? undefined,
    });
    return { draft, actions };
  });
}

function submit(result: { current: { actions: ReturnType<typeof useConnectionActions> } }) {
  return result.current.actions.handleSubmit({
    preventDefault: () => {},
  } as React.FormEvent);
}

describe("useConnectionActions", () => {
  beforeEach(() => {
    for (const mutation of Object.values(mutationsMock)) mutation.mutateAsync.mockReset();
  });

  it("tests the built draft config and stores the result", async () => {
    mutationsMock.test.mutateAsync.mockResolvedValue(makeTestResponse());
    const { result } = renderActions();
    await act(async () => {
      await result.current.actions.handleTest();
    });
    expect(mutationsMock.test.mutateAsync).toHaveBeenCalledWith({
      targetId: "Plex",
      config: expect.objectContaining({
        base_url: "https://dispatch.example.test",
        project_id: 12,
      }),
    });
    expect(result.current.draft.testResult).toMatchObject({ ok: true });
    expect(result.current.draft.statusOptions.length).toBe(2);
  });

  it("does not call the test API when validation fails", async () => {
    const { result } = renderActions();
    act(() => result.current.draft.setDraftField("project_id", ""));
    await act(async () => {
      await result.current.actions.handleTest();
    });
    expect(mutationsMock.test.mutateAsync).not.toHaveBeenCalled();
    expect(result.current.draft.error).toBe("Fix the highlighted fields before continuing.");
  });

  it("saves the draft, reseeds the baseline and reports success", async () => {
    mutationsMock.save.mutateAsync.mockResolvedValue(
      makeConnection({ revision: 4, base_url: "https://saved.example.test" }),
    );
    const { result } = renderActions();
    act(() => result.current.draft.setDraftField("base_url", "https://draft.example.test"));
    await act(async () => {
      await submit(result);
    });

    expect(mutationsMock.save.mutateAsync).toHaveBeenCalledWith({
      targetId: "Plex",
      body: {
        enabled: true,
        auto_push: true,
        expected_revision: 3,
        confirm_abandon: false,
        config: expect.objectContaining({ base_url: "https://draft.example.test" }),
      },
    });
    expect(result.current.draft.draft.base_url).toBe("https://saved.example.test");
    expect(result.current.draft.successMessage).toBe("Connection saved.");
    expect(result.current.draft.dirty).toBe(false);
  });

  it("asks for confirmation before saving a project change", async () => {
    const { result } = renderActions();
    act(() => result.current.draft.setDraftField("project_id", "34"));
    await act(async () => {
      await submit(result);
    });
    expect(mutationsMock.save.mutateAsync).not.toHaveBeenCalled();
    expect(result.current.actions.confirmProjectOpen).toBe(true);

    mutationsMock.save.mutateAsync.mockResolvedValue(makeConnection({ project_id: 34 }));
    await act(async () => {
      await result.current.actions.handleConfirmProjectChange();
    });
    expect(result.current.actions.confirmProjectOpen).toBe(false);
    expect(mutationsMock.save.mutateAsync).toHaveBeenCalledWith(
      expect.objectContaining({
        body: expect.objectContaining({ confirm_abandon: true }),
      }),
    );
    expect(result.current.draft.successMessage).toMatch(/previous project were abandoned/);
  });

  it("uses capability-neutral default messages when no renderer copy is supplied", async () => {
    mutationsMock.save.mutateAsync.mockResolvedValue(makeConnection({ project_id: 34 }));
    mutationsMock.disconnect.mutateAsync.mockResolvedValue({ id: 1, success: true });
    const { result } = renderActions({ messages: null });

    act(() => result.current.draft.setDraftField("project_id", "34"));
    await act(async () => {
      await submit(result);
    });
    expect(result.current.actions.confirmProjectOpen).toBe(true);
    await act(async () => {
      await result.current.actions.handleConfirmProjectChange();
    });
    expect(result.current.draft.successMessage).toBe("Connection saved.");

    act(() => result.current.actions.setConfirmDisconnectOpen(true));
    await act(async () => {
      await result.current.actions.handleDisconnect();
    });
    expect(result.current.draft.successMessage).toBe(
      "Connection disconnected. Stored credentials were cleared.",
    );
  });

  it("opens the abandon confirmation when the backend asks for it", async () => {
    mutationsMock.save.mutateAsync.mockRejectedValueOnce(
      makeApiError("project_change_requires_confirmation: confirm", 409),
    );
    const { result } = renderActions();
    await act(async () => {
      await submit(result);
    });
    expect(result.current.actions.confirmProjectOpen).toBe(true);
  });

  it("surfaces a revision conflict with reload guidance", async () => {
    mutationsMock.save.mutateAsync.mockRejectedValueOnce(
      makeApiError("settings_revision_conflict: stale", 409),
    );
    const { result } = renderActions();
    await act(async () => {
      await submit(result);
    });
    expect(result.current.draft.conflict).toBe(true);
    expect(result.current.draft.error).toMatch(/changed since it was loaded/);
  });

  it("maps backend field errors onto the draft", async () => {
    mutationsMock.save.mutateAsync.mockRejectedValueOnce(
      makeApiError("Invalid integration configuration", 422, {
        base_url: "Enter a valid URL",
      }),
    );
    const { result } = renderActions();
    await act(async () => {
      await submit(result);
    });
    expect(result.current.draft.fieldErrors.base_url).toBe("Enter a valid URL");
    expect(result.current.draft.error).toBe("Invalid integration configuration");
  });

  it("pushes, retries and disconnects with their result messages", async () => {
    mutationsMock.push.mutateAsync.mockResolvedValue({ delivery_id: 55 });
    mutationsMock.retry.mutateAsync.mockResolvedValue({ reset: 2 });
    mutationsMock.disconnect.mutateAsync.mockResolvedValue({ id: 1, success: true });
    const { result } = renderActions();

    await act(async () => {
      await result.current.actions.handlePush();
    });
    expect(result.current.draft.successMessage).toBe("Manual push queued (delivery #55).");

    await act(async () => {
      await result.current.actions.handleRetry();
    });
    expect(result.current.draft.successMessage).toBe("Retried 2 failed deliveries.");

    act(() => result.current.actions.setConfirmDisconnectOpen(true));
    await act(async () => {
      await result.current.actions.handleDisconnect();
    });
    expect(mutationsMock.disconnect.mutateAsync).toHaveBeenCalledWith("Plex");
    expect(result.current.actions.confirmDisconnectOpen).toBe(false);
    expect(result.current.draft.successMessage).toMatch(/Connection disconnected/);
  });

  it("reports push, retry and disconnect failures", async () => {
    mutationsMock.push.mutateAsync.mockRejectedValue(new Error("push broke"));
    mutationsMock.retry.mutateAsync.mockRejectedValue(new Error("retry broke"));
    mutationsMock.disconnect.mutateAsync.mockRejectedValue(new Error("disconnect broke"));
    const { result } = renderActions();

    await act(async () => {
      await result.current.actions.handlePush();
    });
    expect(result.current.draft.error).toBe("push broke");

    await act(async () => {
      await result.current.actions.handleRetry();
    });
    expect(result.current.draft.error).toBe("retry broke");

    await act(async () => {
      await result.current.actions.handleDisconnect();
    });
    expect(result.current.draft.error).toBe("disconnect broke");
  });

  it("resets the draft and reloads the connection", async () => {
    const onReload = vi.fn(async () => {});
    const { result } = renderActions({ onReload });
    act(() => result.current.draft.setDraftField("base_url", "https://draft.example.test"));
    await act(async () => {
      await result.current.actions.handleReload();
    });
    expect(result.current.draft.draft.base_url).toBe("https://dispatch.example.test");
    expect(onReload).toHaveBeenCalledTimes(1);
  });
});
