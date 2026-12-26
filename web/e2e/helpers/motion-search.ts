/** Motion search flows shared by the specs that need a search running. */

import { expect } from "@playwright/test";
import type { FrigateApp } from "../fixtures/frigate-test";

/** The job id the mocked start request returns. */
export const MOTION_SEARCH_JOB = "job-1";

/** Open motion search from history, draw a triangle, and start the search. */
export async function startMotionSearch(frigateApp: FrigateApp) {
  const page = frigateApp.page;
  const playbackTime = Math.floor(Date.now() / 1000) - 300;
  await page.route("**/api/*/recordings**", (route) =>
    route.fulfill({ json: [] }),
  );
  await page.route("**/api/recordings/unavailable**", (route) =>
    route.fulfill({ json: [] }),
  );

  await page.route("**/api/front_door/search/motion", (route) =>
    route.fulfill({ json: { success: true, job_id: MOTION_SEARCH_JOB } }),
  );

  await frigateApp.goto(`/review?timestamp=front_door_${playbackTime}`);
  if (frigateApp.isMobile) {
    await page
      .getByRole("button", { name: /filters/i })
      .first()
      .click({ timeout: 15_000 });
    await page.getByRole("button", { name: "Motion Search" }).click();
  } else {
    await page
      .getByRole("button", { name: "Actions" })
      .click({ timeout: 15_000 });
    await page.getByRole("menuitem", { name: "Motion Search" }).click();
  }

  const searchDialog = page.getByRole("dialog", { name: "Motion Search" });
  const canvas = searchDialog.locator("canvas").first();
  await expect(canvas).toBeVisible();

  const box = (await canvas.boundingBox())!;
  const clickAt = (x: number, y: number) =>
    canvas.click({ position: { x: box.width * x, y: box.height * y } });
  await clickAt(0.3, 0.3);
  await clickAt(0.7, 0.3);
  await clickAt(0.5, 0.7);
  await expect(searchDialog.getByText("3 points")).toBeVisible();
  await clickAt(0.3, 0.3);
  const startSearch = searchDialog.getByRole("button", {
    name: "Start Search",
  });
  await expect(startSearch).toBeEnabled();
  await startSearch.click();
  await expect(searchDialog).toHaveCount(0);
}
