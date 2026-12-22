import { QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactElement } from "react";
import { createMemoryRouter, Link, Outlet, RouterProvider, useNavigate } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createQueryClient } from "../api/query-client";
import { type MatchRule, matchRulesAPI } from "../api/rules";
import { makeApiError } from "../test/apiError";
import { isNotFoundError, RuleProgramPage } from "./RuleProgram";

const getMock = vi.fn();
const updateMock = vi.fn();
const warningMock = vi.fn();

vi.mock("../api/rules", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/rules")>();
  return {
    ...actual,
    matchRulesAPI: {
      get: (...args: unknown[]) => getMock(...args),
      update: (...args: unknown[]) => updateMock(...args),
      clone: vi.fn(),
    },
  };
});

vi.mock("../lib/pollingConfig", () => ({
  POLLING_CONFIG: { DEFAULT_INTERVAL: 50, EXPLORE_CACHE_TTL: 60_000 },
}));

vi.mock("sonner", () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
    warning: (...args: unknown[]) => warningMock(...args),
  },
}));

vi.mock("../features/rules/ProgramCanvas", async () => {
  const React = await import("react");
  interface StubProps {
    ruleName: string;
    serverCanvasKey?: string;
    onNameChange: (name: string) => void;
    onSave: (canvas: { nodes: []; edges: [] }) => void;
  }
  function ProgramCanvasStub(props: StubProps): ReactElement {
    return React.createElement(
      "div",
      null,
      React.createElement("span", { "data-testid": "rule-name" }, props.ruleName),
      React.createElement("span", { "data-testid": "server-key" }, props.serverCanvasKey ?? ""),
      React.createElement("input", {
        "aria-label": "stub name input",
        value: props.ruleName,
        onChange: (e: { target: { value: string } }) => props.onNameChange(e.target.value),
      }),
      React.createElement(
        "button",
        { type: "button", onClick: () => props.onNameChange("Edited name") },
        "edit name",
      ),
      React.createElement(
        "button",
        { type: "button", onClick: () => props.onSave({ nodes: [], edges: [] }) },
        "save stub",
      ),
    );
  }
  return { ProgramCanvas: ProgramCanvasStub };
});

/** Sidebar layout mirroring the real app layout: plain router Links + back. */
function LayoutStub(): ReactElement {
  const navigate = useNavigate();
  return (
    <div>
      <nav>
        <Link to="/">Dashboard</Link>
        <Link to="/settings/matching">Match Rules</Link>
        <button type="button" onClick={() => navigate(-1)}>
          browser back
        </button>
      </nav>
      <Outlet />
    </div>
  );
}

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

function renderPage(initialEntries: string[] = ["/settings/matching/1"], initialIndex?: number) {
  const router = createMemoryRouter(
    [
      {
        element: <LayoutStub />,
        children: [
          { path: "/", element: <div>Dashboard page</div> },
          { path: "/settings/matching", element: <div>Rules list</div> },
          { path: "/settings/matching/:ruleId", element: <RuleProgramPage /> },
        ],
      },
    ],
    { initialEntries, initialIndex },
  );
  const client = createQueryClient();
  client.setDefaultOptions({
    queries: { staleTime: 30_000, refetchOnWindowFocus: false, retry: false },
    mutations: { retry: false },
  });
  return {
    router,
    ...render(
      <QueryClientProvider client={client}>
        <RouterProvider router={router} />
      </QueryClientProvider>,
    ),
  };
}

function deferred<T>() {
  let resolve: (value: T) => void = () => {};
  let reject: (err: unknown) => void = () => {};
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

describe("RuleProgramPage poll errors", () => {
  beforeEach(() => {
    getMock.mockReset();
    updateMock.mockReset();
    warningMock.mockReset();
  });

  it("classifies only 404s as not-found", () => {
    expect(isNotFoundError(makeApiError("missing", 404))).toBe(true);
    expect(isNotFoundError(makeApiError("boom", 500))).toBe(false);
    expect(isNotFoundError(new Error("network down"))).toBe(false);
    expect(isNotFoundError(null)).toBe(false);
  });

  it("navigates away on an initial 404", async () => {
    getMock.mockRejectedValue(makeApiError("Match rule 1 not found", 404));

    renderPage();

    expect(await screen.findByText("Rules list")).toBeInTheDocument();
  });

  it("shows an inline error with retry on an initial transient failure, then recovers", async () => {
    getMock.mockRejectedValue(makeApiError("backend down", 500));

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
    const breadcrumb = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(breadcrumb).toHaveTextContent("Settings");
    expect(breadcrumb).toHaveTextContent("Match rules / Server Rule");

    // Dirty the rule, then make polls fail transiently.
    fireEvent.click(screen.getByRole("button", { name: /edit name/i }));
    expect(screen.getByTestId("rule-name")).toHaveTextContent("Edited name");

    getMock.mockRejectedValue(makeApiError("backend down", 500));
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

    getMock.mockRejectedValue(makeApiError("gone", 404));
    expect(await screen.findByText("Rules list")).toBeInTheDocument();
  });

  it("exposes the API surface used by the page", () => {
    expect(matchRulesAPI.get).toBeDefined();
  });
});

describe("RuleProgramPage navigation guard (data router)", () => {
  beforeEach(() => {
    getMock.mockReset();
    updateMock.mockReset();
    warningMock.mockReset();
  });

  it("blocks a sidebar Link click while dirty; cancel stays, confirm proceeds", async () => {
    getMock.mockResolvedValue(makeRule());
    renderPage();
    expect(await screen.findByTestId("rule-name")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /edit name/i }));
    expect(screen.getByTestId("rule-name")).toHaveTextContent("Edited name");

    fireEvent.click(screen.getByRole("link", { name: /Dashboard/i }));
    expect(await screen.findByText("Discard unsaved changes?")).toBeInTheDocument();
    // Editor remained mounted; navigation was held by the blocker.
    expect(screen.getByTestId("rule-name")).toHaveTextContent("Edited name");
    expect(screen.queryByText("Dashboard page")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /^Cancel$/i }));
    await waitFor(() => {
      expect(screen.queryByText("Discard unsaved changes?")).not.toBeInTheDocument();
    });
    expect(screen.getByTestId("rule-name")).toHaveTextContent("Edited name");

    fireEvent.click(screen.getByRole("link", { name: /Dashboard/i }));
    expect(await screen.findByText("Discard unsaved changes?")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Discard changes/i }));
    expect(await screen.findByText("Dashboard page")).toBeInTheDocument();
  });

  it("blocks history back while dirty", async () => {
    getMock.mockResolvedValue(makeRule());
    renderPage(["/settings/matching", "/settings/matching/1"], 1);
    expect(await screen.findByTestId("rule-name")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /edit name/i }));

    fireEvent.click(screen.getByRole("button", { name: /browser back/i }));
    expect(await screen.findByText("Discard unsaved changes?")).toBeInTheDocument();
    expect(screen.getByTestId("rule-name")).toHaveTextContent("Edited name");
    expect(screen.queryByText("Rules list")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Discard changes/i }));
    expect(await screen.findByText("Rules list")).toBeInTheDocument();
  });
});

describe("RuleProgramPage save in flight", () => {
  beforeEach(() => {
    getMock.mockReset();
    updateMock.mockReset();
    warningMock.mockReset();
  });

  it("clears dirty and syncs the server echo when nothing changed during save", async () => {
    getMock.mockResolvedValue(makeRule());
    const save = deferred<MatchRule>();
    updateMock.mockReturnValue(save.promise);

    renderPage();
    expect(await screen.findByTestId("rule-name")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("stub name input"), {
      target: { value: "Draft name" },
    });
    fireEvent.click(screen.getByRole("button", { name: /save stub/i }));
    await waitFor(() => expect(updateMock).toHaveBeenCalledTimes(1));

    const updated = makeRule({
      name: "Draft name",
      updated_at: "2026-01-02T00:00:00Z",
    });
    getMock.mockResolvedValue(updated);
    save.resolve(updated);

    await waitFor(() => {
      expect(screen.getByTestId("server-key")).toHaveTextContent("1:2026-01-02T00:00:00Z");
    });
    expect(warningMock).not.toHaveBeenCalled();

    // Dirty cleared: sidebar navigation proceeds without a dialog.
    fireEvent.click(screen.getByRole("link", { name: /Dashboard/i }));
    expect(await screen.findByText("Dashboard page")).toBeInTheDocument();
    expect(screen.queryByText("Discard unsaved changes?")).not.toBeInTheDocument();
  });

  it("does not wipe edits made during an in-flight save and stays dirty", async () => {
    getMock.mockResolvedValue(makeRule());
    const save = deferred<MatchRule>();
    updateMock.mockReturnValue(save.promise);

    renderPage();
    expect(await screen.findByTestId("rule-name")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("stub name input"), {
      target: { value: "Draft name" },
    });
    fireEvent.click(screen.getByRole("button", { name: /save stub/i }));
    await waitFor(() => expect(updateMock).toHaveBeenCalledTimes(1));

    // Edit while the request is in flight.
    fireEvent.change(screen.getByLabelText("stub name input"), {
      target: { value: "Draft name v2" },
    });

    save.resolve(makeRule({ name: "Draft name", updated_at: "2026-01-02T00:00:00Z" }));

    await waitFor(() => {
      expect(warningMock).toHaveBeenCalled();
    });
    // The newer edit survived; the server echo was not adopted.
    expect(screen.getByLabelText("stub name input")).toHaveValue("Draft name v2");
    expect(screen.getByTestId("server-key")).toHaveTextContent("1:2026-01-01T00:00:00Z");

    // Still dirty: leaving is blocked by the guard.
    fireEvent.click(screen.getByRole("link", { name: /Dashboard/i }));
    expect(await screen.findByText("Discard unsaved changes?")).toBeInTheDocument();
    expect(screen.getByLabelText("stub name input")).toHaveValue("Draft name v2");
  });
});
