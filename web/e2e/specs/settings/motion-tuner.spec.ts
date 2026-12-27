/**
 * Motion tuner -- MEDIUM tier.
 */

import { test, expect } from "../../fixtures/frigate-test";

test.describe("Motion tuner @medium @mobile", () => {
  test.use({ expectedErrors: [/ERR_FAILED/] });

  test("a save that gets no response says why", async ({ frigateApp }) => {
    await frigateApp.page.route("**/api/config/set**", (route) =>
      route.abort(),
    );
    await frigateApp.page.route("**/api/config/raw_paths", (route) =>
      route.fulfill({ json: { cameras: {}, go2rtc: { streams: {} } } }),
    );
    await frigateApp.goto("/settings?page=motionTuner");
    await frigateApp.page
      .getByRole("switch", { name: "Improve Contrast" })
      .click();
    await frigateApp.page.getByRole("button", { name: "Save" }).click();

    await expect(
      frigateApp.page.getByText("Failed to save config changes: Network Error"),
    ).toBeVisible();
  });
});
