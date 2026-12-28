import { QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { expectNoSeriousAxeViolations } from "@ui/test/axe";
import { HttpResponse, http } from "msw";
import { toast } from "sonner";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createQueryClient } from "../api/query-client";
import type { TrustedCA, TrustedCADetail } from "../api/trusted-cas";
import { server } from "../test/server";
import { TrustedCasSettingsPage } from "./TrustedCasSettings";

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}));

const LIST_PATH = "/api/v1/settings/trusted-cas";
const PEM =
  "-----BEGIN CERTIFICATE-----\nMIIBszCCAVugAwIBAgIUexamplecertificate\n-----END CERTIFICATE-----\n";
const CA: TrustedCA = {
  id: 1,
  name: "Test CA",
  fingerprint: "abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789",
  created_at: "2026-01-02T03:04:05Z",
};

function renderPage() {
  const client = createQueryClient();
  client.setDefaultOptions({
    queries: { retry: false, refetchOnWindowFocus: false },
    mutations: { retry: false },
  });
  const view = render(
    <QueryClientProvider client={client}>
      <TrustedCasSettingsPage />
    </QueryClientProvider>,
  );
  return { ...view, client };
}

function problem(status: number, detail: string, extra: Record<string, unknown> = {}) {
  return HttpResponse.json(
    {
      type: "about:blank",
      title: "Error",
      status,
      detail,
      code: status === 422 ? "validation_error" : "conflict",
      ...extra,
    },
    { status, headers: { "content-type": "application/problem+json" } },
  );
}

function installList(cas: TrustedCA[]) {
  const state = { cas: [...cas], listCalls: 0 };
  server.use(
    http.get(LIST_PATH, () => {
      state.listCalls += 1;
      return HttpResponse.json(state.cas);
    }),
  );
  return state;
}

beforeEach(() => {
  vi.mocked(toast.success).mockClear();
  vi.mocked(toast.error).mockClear();
});

describe("TrustedCasSettingsPage", () => {
  it("renders desktop rows and mobile cards with actions and has no serious axe violations", async () => {
    installList([CA]);
    const { container } = renderPage();

    const table = await screen.findByRole("table");
    expect(within(table).getByText("Test CA")).toBeInTheDocument();
    expect(within(table).getByText("abcdef0123456789…")).toBeInTheDocument();
    expect(within(table).getByText("Jan 2, 2026")).toBeInTheDocument();

    const cards = within(screen.getByRole("list"));
    expect(cards.getByText("Test CA")).toBeInTheDocument();
    expect(cards.getByText("abcdef0123456789…")).toBeInTheDocument();
    expect(cards.getByRole("button", { name: "View Test CA certificate" })).toBeInTheDocument();
    expect(cards.getByRole("button", { name: "Delete Test CA" })).toBeInTheDocument();

    await expectNoSeriousAxeViolations(container);
  });

  it("shows the empty state and opens the add dialog from it", async () => {
    installList([]);
    const { container } = renderPage();

    expect(await screen.findByText("No trusted CAs configured")).toBeInTheDocument();
    const addButtons = screen.getAllByRole("button", { name: "Add CA" });
    fireEvent.click(addButtons[addButtons.length - 1]);
    expect(await screen.findByRole("dialog", { name: "Add Trusted CA" })).toBeInTheDocument();
    await expectNoSeriousAxeViolations(container);
  });

  it("shows a loading state while the list request is pending", async () => {
    let resolveList!: (value: TrustedCA[]) => void;
    const pending = new Promise<TrustedCA[]>((resolve) => {
      resolveList = resolve;
    });
    server.use(
      http.get(LIST_PATH, async () => {
        const rows = await pending;
        return HttpResponse.json(rows);
      }),
    );
    renderPage();
    expect(await screen.findByText("Loading trusted CAs…")).toBeInTheDocument();
    resolveList([CA]);
    expect(await screen.findByRole("table")).toBeInTheDocument();
  });

  it("surfaces a load error and retries", async () => {
    let calls = 0;
    server.use(
      http.get(LIST_PATH, () => {
        calls += 1;
        if (calls === 1) return problem(500, "Backend unavailable");
        return HttpResponse.json([CA]);
      }),
    );
    renderPage();
    expect(await screen.findByText("Backend unavailable")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("table")).toBeInTheDocument();
    expect(calls).toBe(2);
  });

  it("validates required fields client-side without calling create", async () => {
    installList([]);
    const posts: unknown[] = [];
    server.use(
      http.post(LIST_PATH, async ({ request }) => {
        posts.push(await request.json());
        return HttpResponse.json(CA, { status: 201 });
      }),
    );
    renderPage();
    await screen.findByText("No trusted CAs configured");
    fireEvent.click(screen.getAllByRole("button", { name: "Add CA" })[0]);

    const dialog = await screen.findByRole("dialog", { name: "Add Trusted CA" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Add CA" }));

    expect(await within(dialog).findByText("Name is required.")).toBeInTheDocument();
    expect(within(dialog).getByText("Certificate content is required.")).toBeInTheDocument();
    expect(posts).toEqual([]);
    await expectNoSeriousAxeViolations(document.body);
  });

  it("creates a CA with the typed PEM payload, toasts, closes and refreshes", async () => {
    const state = installList([]);
    const posts: unknown[] = [];
    server.use(
      http.post(LIST_PATH, async ({ request }) => {
        const body = (await request.json()) as { name: string; content: string };
        posts.push(body);
        const created: TrustedCA = { ...CA, id: 2, name: body.name };
        state.cas = [created];
        return HttpResponse.json(created, { status: 201 });
      }),
    );
    renderPage();
    await screen.findByText("No trusted CAs configured");
    fireEvent.click(screen.getAllByRole("button", { name: "Add CA" })[0]);
    const dialog = await screen.findByRole("dialog", { name: "Add Trusted CA" });

    fireEvent.change(within(dialog).getByLabelText("Name"), {
      target: { value: "Internal Lidarr CA" },
    });
    fireEvent.change(within(dialog).getByLabelText("Certificate (PEM)"), {
      target: { value: PEM },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Add CA" }));

    await waitFor(() => expect(posts).toEqual([{ name: "Internal Lidarr CA", content: PEM }]));
    expect(toast.success).toHaveBeenCalledWith("Trusted CA added");
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Add Trusted CA" })).not.toBeInTheDocument(),
    );
    expect(await screen.findByRole("table")).toHaveTextContent("Internal Lidarr CA");
    expect(state.listCalls).toBeGreaterThanOrEqual(2);
  });

  it("uploads a certificate file, derives the name and rejects private keys/invalid files", async () => {
    installList([]);
    renderPage();
    await screen.findByText("No trusted CAs configured");
    fireEvent.click(screen.getAllByRole("button", { name: "Add CA" })[0]);
    const dialog = await screen.findByRole("dialog", { name: "Add Trusted CA" });
    const input = dialog.querySelector('input[type="file"]') as HTMLInputElement;

    const good = new File([PEM], "my-root.pem", { type: "application/x-pem-file" });
    fireEvent.change(input, { target: { files: [good] } });
    expect(await within(dialog).findByLabelText("Name")).toHaveValue("my-root");
    expect(within(dialog).getByLabelText("Certificate (PEM)")).toHaveValue(PEM);

    const privateKey = new File(
      ["-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n"],
      "bad.pem",
      { type: "application/x-pem-file" },
    );
    fireEvent.change(input, { target: { files: [privateKey] } });
    expect(await within(dialog).findByText(/Private keys are not accepted/)).toBeInTheDocument();
    expect(within(dialog).getByLabelText("Certificate (PEM)")).toHaveValue("");

    const notCert = new File(["hello"], "notes.pem", { type: "application/x-pem-file" });
    fireEvent.change(input, { target: { files: [notCert] } });
    expect(
      await within(dialog).findByText(/does not appear to be a PEM certificate/),
    ).toBeInTheDocument();

    const wrongType = new File(["hello"], "notes.txt", { type: "text/plain" });
    fireEvent.change(input, { target: { files: [wrongType] } });
    expect(await within(dialog).findByText(/Invalid file type/)).toBeInTheDocument();
    await expectNoSeriousAxeViolations(document.body);
  });

  it("renders 422 field errors and 409 duplicate errors without echoing content", async () => {
    installList([]);
    server.use(
      http.post(LIST_PATH, async ({ request }) => {
        const body = (await request.json()) as { content: string };
        if (body.content.includes("MARKER-422")) {
          return problem(422, "Request validation failed", {
            errors: [
              {
                field: "content",
                code: "invalid",
                detail: "Content must be valid PEM-encoded X.509 certificate(s).",
              },
            ],
          });
        }
        return problem(409, "This certificate already exists");
      }),
    );
    renderPage();
    await screen.findByText("No trusted CAs configured");
    fireEvent.click(screen.getAllByRole("button", { name: "Add CA" })[0]);
    const dialog = await screen.findByRole("dialog", { name: "Add Trusted CA" });
    fireEvent.change(within(dialog).getByLabelText("Name"), {
      target: { value: "Existing CA" },
    });
    const markerContent = `${PEM}MARKER-422`;
    fireEvent.change(within(dialog).getByLabelText("Certificate (PEM)"), {
      target: { value: markerContent },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Add CA" }));

    expect(
      await within(dialog).findByText("Content must be valid PEM-encoded X.509 certificate(s)."),
    ).toBeInTheDocument();
    const alertText = within(dialog)
      .getAllByRole("alert")
      .map((element) => element.textContent)
      .join(" ");
    expect(alertText).not.toContain("MARKER-422");

    fireEvent.change(within(dialog).getByLabelText("Certificate (PEM)"), {
      target: { value: PEM },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Add CA" }));
    expect(await within(dialog).findByText("This certificate already exists")).toBeInTheDocument();
    expect(screen.getByRole("dialog", { name: "Add Trusted CA" })).toBeInTheDocument();
    await expectNoSeriousAxeViolations(document.body);
  });

  it("loads certificate detail after showing a loading state and displays the full data", async () => {
    installList([CA]);
    let resolveDetail!: (value: TrustedCADetail) => void;
    const pending = new Promise<TrustedCADetail>((resolve) => {
      resolveDetail = resolve;
    });
    server.use(
      http.get(`${LIST_PATH}/1`, async () => {
        const detail = await pending;
        return HttpResponse.json(detail);
      }),
    );
    renderPage();
    const cards = within(await screen.findByRole("list"));
    fireEvent.click(cards.getByRole("button", { name: "View Test CA certificate" }));

    const dialog = await screen.findByRole("dialog", { name: "Test CA" });
    expect(within(dialog).getByRole("status")).toHaveTextContent("Loading certificate…");

    resolveDetail({ ...CA, content: PEM });
    expect(await within(dialog).findByText(CA.fingerprint)).toBeInTheDocument();
    expect(within(dialog).getByText(/BEGIN CERTIFICATE/)).toBeInTheDocument();
    await expectNoSeriousAxeViolations(document.body);
  });

  it("confirms before deleting, supports cancel, shows errors, and deletes", async () => {
    const state = installList([CA]);
    const deleteCalls: number[] = [];
    let failDelete = true;
    server.use(
      http.delete(`${LIST_PATH}/1`, () => {
        deleteCalls.push(1);
        if (failDelete) return problem(500, "Could not delete certificate");
        state.cas = [];
        return new HttpResponse(null, { status: 204 });
      }),
    );
    renderPage();
    const cards = within(await screen.findByRole("list"));

    fireEvent.click(cards.getByRole("button", { name: "Delete Test CA" }));
    let dialog = await screen.findByRole("dialog", { name: "Delete CA certificate?" });
    expect(within(dialog).getByText(/Test CA/)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(deleteCalls).toEqual([]);

    fireEvent.click(cards.getByRole("button", { name: "Delete Test CA" }));
    dialog = await screen.findByRole("dialog", { name: "Delete CA certificate?" });
    await expectNoSeriousAxeViolations(document.body);
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete CA certificate" }));
    expect(await within(dialog).findByText("Could not delete certificate")).toBeInTheDocument();
    expect(screen.queryByText("No trusted CAs configured")).not.toBeInTheDocument();

    failDelete = false;
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete CA certificate" }));
    await waitFor(() => expect(deleteCalls).toHaveLength(2));
    expect(toast.success).toHaveBeenCalledWith("Trusted CA deleted");
    await waitFor(() =>
      expect(
        screen.queryByRole("dialog", { name: "Delete CA certificate?" }),
      ).not.toBeInTheDocument(),
    );
    expect(await screen.findByText("No trusted CAs configured")).toBeInTheDocument();
  });
});
