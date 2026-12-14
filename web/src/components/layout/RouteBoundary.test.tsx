import { fireEvent, render, screen } from "@testing-library/react";
import { Link, MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { RouteBoundary } from "./Ampy3AppLayout";

function Boom(): never {
  throw new Error("page exploded");
}

function renderRoutes() {
  return render(
    <MemoryRouter initialEntries={["/boom"]}>
      <Link to="/ok">go ok</Link>
      <Routes>
        <Route element={<RouteBoundary />}>
          <Route path="/boom" element={<Boom />} />
          <Route path="/ok" element={<p>healthy page</p>} />
        </Route>
      </Routes>
    </MemoryRouter>,
  );
}

describe("RouteBoundary", () => {
  beforeEach(() => {
    // The boundary logs the caught error; keep test output clean.
    vi.spyOn(console, "error").mockImplementation(() => {});
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders the reload/home fallback when a route crashes, instead of a blank screen", async () => {
    renderRoutes();

    expect(await screen.findByText(/load this page/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /reload page/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /go to dashboard/i })).toBeInTheDocument();
  });

  it("resets on navigation away from a crashed route", async () => {
    renderRoutes();

    expect(await screen.findByText(/load this page/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("link", { name: "go ok" }));

    expect(await screen.findByText("healthy page")).toBeInTheDocument();
    expect(screen.queryByText(/load this page/i)).not.toBeInTheDocument();
  });
});
