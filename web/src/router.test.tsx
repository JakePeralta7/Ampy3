import { describe, expect, it } from "vitest";

import { createAppBrowserRouter, routes } from "./router";

describe("app router", () => {
  it("builds a data router rooted at the app layout with all page routes as children", () => {
    const router = createAppBrowserRouter();

    // The blocker-capable router exists and carries the full route table.
    expect(router).toBeDefined();
    const root = router.routes[0];
    expect(root?.path).toBe("/");
    expect(root?.children?.length).toBe(routes.length);
    const childPaths = root?.children?.map((child) => child.path) ?? [];
    expect(childPaths).toContain("/settings");
    expect(childPaths).toContain("/login");
  });
});
