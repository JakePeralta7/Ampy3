import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactElement } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../api/client";
import { type MatchRule, matchRulesAPI } from "../api/rules";
import { isNotFoundError, RuleProgramPage } from "./RuleProgram";

const getMock = vi.fn();

vi.mock("../api/rules", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/rules")>();
  return {
    ...actual,
    matchRulesAPI: {
      get: (...args: unknown[]) => getMock(...args),
      update: vi.fn(),
      clone: vi.fn(),
    },
  };
});

vi.mock("../lib/pollingConfig", () => ({
  POLLING_CONFIG: { DEFAULT_INTERVAL: 50, EXPLORE_CACHE_TTL: 60_000 },
}));

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

vi.mock("../features/rules/ProgramCanvas", async () => {
  const React = await import("react");
  interface StubProps {
    ruleName: string;
    serverCanvasKey?: string;
    onNameChange: (name: string) => void;
  }
  function ProgramCanvasStub(props: StubProps): ReactElement {
    return React.createElement(
      "div",
      null,
      React.createElement("span", { "data-testid": "rule-name" }, props.ruleName),
      React.createElement("span", { "data-testid": "server-key" }, props.serverCanvasKey ?? ""),
      React.createElement(
        "button",
        { type: "button", onClick: () => props.onNameChange("Edited name") },
        "edit name",
      ),
    );
  }
  return { ProgramCanvas: ProgramCanvasStub };
});

function makeRule(overrides: Partial<MatchRule> = {}): MatchRule {
  return {
    id: 1,
    name: "Server Rule",
    description: null,
    priority: 0,
    is_active: true,
    is_default: false,
    yaml_content: "name: Server Rule",
    canvas: { nodes: [], edges: [] },
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    ...overrides,
  };
}

function renderPage() {
  return render(
    <MemoryRouter initialEntries={["/settings/matching/1"]}>
      <Routes>
        <Route path="/settings/matching/:ruleId" element={<RuleProgramPage />} />
        <Route path="/settings/matching" element={<div>Rules list</div>} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("RuleProgramPage poll errors", () => {
  beforeEach(() => {
    getMock.mockReset();
  });

  it("classifies only 404s as not-found", () => {
    expect(isNotFoundError(new ApiError("missing", 404))).toBe(true);
    expect(isNotFoundError(new ApiError("boom", 500))).toBe(false);
    expect(isNotFoundError(new Error("network down"))).toBe(false);
    expect(isNotFoundError(null)).toBe(false);
  });

  it("navigates away on an initial 404", async () => {
    getMock.mockRejectedValue(new ApiError("Match rule 1 not found", 404));

    renderPage();

    expect(await screen.findByText("Rules list")).toBeInTheDocument();
  });

  it("shows an inline error with retry on an initial transient failure, then recovers", async () => {
    getMock.mockRejectedValue(new ApiError("backend down", 500));

    renderPage();

    expect(await screen.findByRole("alert")).toHaveTextContent(/backend down/);
    expect(screen.queryByText("Rules list")).not.toBeInTheDocument();

    getMock.mockResolvedValue(makeRule());
    fireEvent.click(screen.getByRole("button", { name: /Retry/i }));

    expect(await screen.findByTestId("rule-name")).toHaveTextContent("Server Rule");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("keeps editing (and unsaved work) across a transient poll failure", async () => {
    getMock.mockResolvedValue(makeRule());

    renderPage();
    expect(await screen.findByTestId("rule-name")).toHaveTextContent("Server Rule");

    // Dirty the rule, then make polls fail transiently.
    fireEvent.click(screen.getByRole("button", { name: /edit name/i }));
    expect(screen.getByTestId("rule-name")).toHaveTextContent("Edited name");

    getMock.mockRejectedValue(new ApiError("backend down", 500));
    expect(await screen.findByRole("alert")).toHaveTextContent(/backend down/);
    // Still editing, edits intact, not ejected to the list.
    expect(screen.getByTestId("rule-name")).toHaveTextContent("Edited name");
    expect(screen.queryByText("Rules list")).not.toBeInTheDocument();

    // Recovery: a successful poll must not clobber the dirty name, and the
    // preserved updated_at keeps serverCanvasKey stable.
    getMock.mockResolvedValue(
      makeRule({ name: "Server Rule v2", updated_at: "2026-01-02T00:00:00Z" }),
    );
    fireEvent.click(screen.getByRole("button", { name: /Retry/i }));

    await waitFor(() => {
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    });
    expect(screen.getByTestId("rule-name")).toHaveTextContent("Edited name");
    expect(screen.getByTestId("server-key")).toHaveTextContent("1:2026-01-01T00:00:00Z");
  });

  it("navigates away when a later poll returns 404", async () => {
    getMock.mockResolvedValue(makeRule());

    renderPage();
    expect(await screen.findByTestId("rule-name")).toBeInTheDocument();

    getMock.mockRejectedValue(new ApiError("gone", 404));
    expect(await screen.findByText("Rules list")).toBeInTheDocument();
  });

  it("exposes the API surface used by the page", () => {
    expect(matchRulesAPI.get).toBeDefined();
  });
});
