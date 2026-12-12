import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import { LoginPage } from "./Login";

vi.mock("../contexts/AuthContext", () => ({
  useAuth: () => ({ login: vi.fn(), requireAuth: true, loading: false, user: null }),
}));

function renderLogin(errorKey?: string) {
  const path = errorKey ? `/login?error=${encodeURIComponent(errorKey)}` : "/login";
  return render(
    <MemoryRouter initialEntries={[path]}>
      <LoginPage />
    </MemoryRouter>,
  );
}

describe("LoginPage error query param", () => {
  it.each(["toString", "constructor", "__proto__", "prototype", "hasOwnProperty"])(
    "renders a generic message for hostile key %s instead of a prototype member",
    (key) => {
      renderLogin(key);
      expect(screen.getByText("An error occurred.")).toBeInTheDocument();
    },
  );

  it("renders the specific message for a known error key", () => {
    renderLogin("not_authorized");
    expect(
      screen.getByText("Your Plex account is not authorized to access this application."),
    ).toBeInTheDocument();
  });

  it("renders no alert without an error param", () => {
    renderLogin();
    expect(screen.queryByText("An error occurred.")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /sign in with plex/i })).toBeInTheDocument();
  });
});
