import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { SettingsFormChrome, useSettingsSummaryErrors } from "./SettingsFormChrome";

describe("useSettingsSummaryErrors", () => {
  it("falls back to the banner error only when there are no field errors", () => {
    expect(
      useSettingsSummaryErrors({
        fieldErrors: {},
        error: "Backend down",
        order: [],
        fieldIdByName: {},
      }),
    ).toEqual([{ message: "Backend down" }]);

    expect(
      useSettingsSummaryErrors({
        fieldErrors: { app_url: "App URL must be absolute" },
        error: "Backend down",
        order: ["app_url"],
        fieldIdByName: { app_url: "app-url" },
      }),
    ).toEqual([{ fieldId: "app-url", message: "App URL must be absolute" }]);
  });
});

describe("SettingsFormChrome", () => {
  it("renders the error summary, alert banners and restart notice together", () => {
    render(
      <SettingsFormChrome
        documentTitle="Test"
        fieldErrors={{}}
        error="Backend down"
        success
        restartRequired={["celery_worker_concurrency"]}
        order={[]}
        fieldIdByName={{}}
      />,
    );

    expect(screen.getAllByText("Backend down")).toHaveLength(2);
    expect(screen.getByText("Settings saved successfully")).toBeInTheDocument();
    expect(screen.getByText("Restart required to apply changes")).toBeInTheDocument();
  });
});
