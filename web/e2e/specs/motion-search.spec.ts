/**
 * Motion search results -- HIGH tier.
 *
 * "No pixel changes detected" is an answer, so it only appears once a search
 * has finished.
 */

import { test, expect, type FrigateApp } from "../fixtures/frigate-test";
import { MOTION_SEARCH_JOB, startMotionSearch } from "../helpers/motion-search";

const NO_CHANGES = "No pixel changes detected in the selected region";
const NO_RESULTS_YET =
  "Run a search to find motion changes in the selected region";

function sendJob(frigateApp: FrigateApp, job: Record<string, unknown>) {
  frigateApp.ws.send(
    "job_state",
    JSON.stringify({ motion_search: { id: MOTION_SEARCH_JOB, ...job } }),
  );
}

test.describe("Motion search results @high @mobile", () => {
  test("a finished search without results says nothing changed", async ({
    frigateApp,
  }) => {
    await startMotionSearch(frigateApp);
    sendJob(frigateApp, { status: "success", results: { results: [] } });

    await expect(frigateApp.page.getByText(NO_CHANGES)).toBeVisible();
  });

  test("a cancelled search doesn't say nothing changed", async ({
    frigateApp,
  }) => {
    await startMotionSearch(frigateApp);
    await frigateApp.page
      .getByRole("button", { name: "Cancel", exact: true })
      .click();

    await expect(frigateApp.page.getByText(NO_RESULTS_YET)).toBeVisible();
    await expect(frigateApp.page.getByText(NO_CHANGES)).toHaveCount(0);
  });

  test("a failed search doesn't say nothing changed", async ({
    frigateApp,
  }) => {
    await startMotionSearch(frigateApp);
    sendJob(frigateApp, { status: "failed", error_message: "ffmpeg exited" });

    await expect(
      frigateApp.page.getByText("Search failed: ffmpeg exited"),
    ).toBeVisible();
    await expect(frigateApp.page.getByText(NO_RESULTS_YET)).toBeVisible();
    await expect(frigateApp.page.getByText(NO_CHANGES)).toHaveCount(0);
  });

  test("a cancelled search keeps the results it found", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    await startMotionSearch(frigateApp);
    const timestamp = Math.floor(Date.now() / 1000) - 600;
    sendJob(frigateApp, {
      status: "running",
      results: { results: [{ timestamp, change_percentage: 12.5 }] },
    });
    await expect(page.getByText("12.5%")).toBeVisible();

    // the searched range, such as "Dec 26, 1:00 PM - Dec 26, 2:00 PM"
    const range = page.getByText(/\d:\d\d.* - .*\d:\d\d/).last();
    await expect(range).toBeVisible();
    await page.getByRole("button", { name: "Cancel", exact: true }).click();

    await expect(page.getByText("Search in progress.")).toHaveCount(0);
    await expect(page.getByText("12.5%")).toBeVisible();
    await expect(range).toBeVisible();
  });
});
