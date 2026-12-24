/**
 * Telemetry settings: the analytics preview shows the report Frigate would
 * send, fetched only when opened, and a saved toggle keeps its new value.
 */

import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { test, expect } from "../../fixtures/frigate-test";
import { configFactory } from "../../fixtures/mock-data/config";

const __dirname = dirname(fileURLToPath(import.meta.url));
const CONFIG_SCHEMA = JSON.parse(
  readFileSync(
    resolve(__dirname, "../../fixtures/mock-data/config-schema.json"),
    "utf-8",
  ),
);

const PREVIEW = {
  schema_version: 1,
  install_id: "0".repeat(32),
  install: { version: "0.19.0-test" },
};

test.describe("telemetry settings: analytics preview @medium", () => {
  test("shows the report on demand", async ({ frigateApp }) => {
    let requests = 0;
    const page = frigateApp.page;

    await page.route("**/api/config/schema.json", (route) =>
      route.fulfill({ json: CONFIG_SCHEMA }),
    );
    await page.route("**/api/config/raw_paths", (route) =>
      route.fulfill({ json: { telemetry: {} } }),
    );
    await page.route("**/api/analytics/preview", (route) => {
      requests += 1;
      return route.fulfill({ json: PREVIEW });
    });

    await frigateApp.goto("/settings?page=systemTelemetry");

    const button = page.getByRole("button", { name: "Preview the report" });
    await expect(button).toBeVisible();
    expect(requests).toBe(0);

    await button.click();

    await expect(page.getByTestId("analytics-preview")).toContainText(
      '"schema_version": 1',
    );
    expect(requests).toBe(1);
  });
});

test.describe("telemetry settings: saving analytics @medium", () => {
  // a session that starts on Live unmounts its hooks on the first route
  // change, which reorders the config hooks SWR asks to refetch after a save
  test("keeps the toggle on after a save reached from Live", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    let analytics = false;

    await page.route("**/api/config/schema.json", (route) =>
      route.fulfill({ json: CONFIG_SCHEMA }),
    );
    await page.route("**/api/config", (route) =>
      route.fulfill({ json: configFactory({ telemetry: { analytics } }) }),
    );
    await page.route("**/api/config/set", (route) => {
      analytics = true;
      return route.fulfill({ json: { success: true } });
    });
    await page.route("**/api/config/raw_paths", (route) =>
      route.fulfill({ json: { telemetry: analytics ? { analytics } : {} } }),
    );

    await frigateApp.goto("/");
    await expect(page.locator("[data-camera='front_door']")).toBeVisible();

    // an in-app route change, as when following a notice link
    await page.evaluate(() => {
      window.history.pushState({}, "", "/settings?page=systemTelemetry");
      window.dispatchEvent(new PopStateEvent("popstate"));
    });

    const toggle = page.getByRole("switch", {
      name: "Share anonymous analytics",
    });
    await expect(toggle).toHaveAttribute("aria-checked", "false");

    await toggle.click();
    const unsaved = page.getByText("You have unsaved changes");
    await expect(unsaved).toBeVisible();
    await page.getByRole("button", { name: "Save", exact: true }).click();

    await expect(page.getByText("Settings saved successfully")).toBeVisible();
    await expect(unsaved).toBeHidden();
    await expect(toggle).toHaveAttribute("aria-checked", "true");
  });
});
