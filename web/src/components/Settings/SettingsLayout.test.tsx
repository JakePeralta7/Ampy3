import { fireEvent, render, screen } from "@testing-library/react";
import { ReactRouterUiProvider } from "@ui/adapters/react-router";
import { useState } from "react";
import { createMemoryRouter, Link, RouterProvider } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { routes } from "../../router";
import { useRegisterSettingsDraft } from "./SettingsDraftGuard";
import { SettingsLayout } from "./SettingsLayout";
import { SettingsPageLayout } from "./SettingsPageLayout";
import { SETTINGS_SECTIONS } from "./settingsSections";

function DirtyNetworkPage() {
  const [dirty, setDirty] = useState(false);
  useRegisterSettingsDraft("network-test", "Network settings", dirty, () => setDirty(false));
  return (
    <SettingsPageLayout title="Network" subtitle="Reverse proxy configuration">
      <button type="button" onClick={() => setDirty(true)}>
        make dirty
      </button>
      <Link to="/settings/server">go to server</Link>
    </SettingsPageLayout>
  );
}

function renderLayout(initialEntry = "/settings/network") {
  const router = createMemoryRouter(
    [
      {
        path: "/settings",
        element: (
          <ReactRouterUiProvider>
            <SettingsLayout />
          </ReactRouterUiProvider>
        ),
        children: [
          { index: true, element: <div>settings index</div> },
          { path: "network", element: <DirtyNetworkPage /> },
          { path: "server", element: <div>Server page</div> },
        ],
      },
    ],
    { initialEntries: [initialEntry] },
  );
  render(<RouterProvider router={router} />);
  return router;
}

describe("SettingsLayout", () => {
  it("lists exactly the route-backed Settings destinations (sidebar, selector and router agree)", () => {
    const settingsRoute = routes.find((route) => route.path === "/settings");
    const routedPaths = (settingsRoute?.children ?? [])
      .map((child) => child.path)
      .filter((path): path is string => path !== undefined && path !== "" && !path.includes(":"))
      .map((path) => `/settings/${path}`)
      .sort();
    expect(routedPaths).toEqual(SETTINGS_SECTIONS.map((section) => section.path).sort());
    expect(SETTINGS_SECTIONS).toHaveLength(10);
    expect(SETTINGS_SECTIONS).toContainEqual(
      expect.objectContaining({ path: "/settings/trusted-cas", label: "Trusted CAs" }),
    );
  });

  it("offers every Settings destination in the mobile selector and navigates between them", () => {
    renderLayout();

    const select = screen.getByLabelText("Settings section") as HTMLSelectElement;
    expect([...select.options].map((option) => option.value)).toEqual(
      SETTINGS_SECTIONS.map((section) => section.path),
    );
    expect([...select.options].map((option) => option.text)).toContain("Trusted CAs");
    expect(select.value).toBe("/settings/network");

    fireEvent.change(select, { target: { value: "/settings/server" } });
    expect(screen.getByText("Server page")).toBeInTheDocument();
  });

  it("renders Settings breadcrumbs inside the page header", () => {
    renderLayout();
    expect(screen.getByRole("navigation", { name: "Breadcrumb" })).toHaveTextContent("Settings");
    expect(screen.getByRole("link", { name: "Settings" })).toBeInTheDocument();
  });

  it("blocks leaving with a dirty draft, keeps you on cancel and discards all on confirm", () => {
    renderLayout();

    fireEvent.click(screen.getByRole("button", { name: "make dirty" }));
    fireEvent.click(screen.getByRole("link", { name: "go to server" }));

    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(screen.getByText("Leave Settings?")).toBeInTheDocument();
    expect(screen.queryByText("Server page")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Stay" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "make dirty" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("link", { name: "go to server" }));
    fireEvent.click(screen.getByRole("button", { name: "Discard all changes" }));
    expect(screen.getByText("Server page")).toBeInTheDocument();
  });
});
