/**
 * Review/Events page tests -- CRITICAL tier.
 *
 * Severity tabs, filter popovers, calendar, show-reviewed toggle,
 * timeline, and the nested-overlay regression migrated from
 * radix-overlay-regressions.spec.ts.
 */

import { test, expect } from "../fixtures/frigate-test";
import { BasePage } from "../pages/base.page";
import { ReviewPage } from "../pages/review.page";
import {
  expectBodyInteractive,
  waitForBodyInteractive,
} from "../helpers/overlay-interaction";

test.describe("Review — severity tabs @critical", () => {
  test("unfiltered Review loads the calendar for all cameras", async ({
    frigateApp,
  }) => {
    const summary = frigateApp.page.waitForRequest(
      "**/api/recordings/summary**",
    );
    await frigateApp.goto("/review");
    const cameras = new URL((await summary).url()).searchParams.get("cameras");
    expect(cameras?.split(",").sort()).toEqual([
      "backyard",
      "front_door",
      "garage",
    ]);
  });

  test("tabs render with Alerts default-on", async ({ frigateApp }) => {
    await frigateApp.goto("/review");
    const review = new ReviewPage(frigateApp.page, !frigateApp.isMobile);
    await expect(review.alertsTab).toBeVisible({ timeout: 10_000 });
    await expect(review.detectionsTab).toBeVisible();
    await expect(review.motionTab).toBeVisible();
    await expect(review.alertsTab).toHaveAttribute("data-state", "on");
  });

  test("clicking Detections flips data-state", async ({ frigateApp }) => {
    await frigateApp.goto("/review");
    const review = new ReviewPage(frigateApp.page, !frigateApp.isMobile);
    await expect(review.alertsTab).toBeVisible({ timeout: 10_000 });
    await review.detectionsTab.click();
    await expect(review.detectionsTab).toHaveAttribute("data-state", "on");
    await expect(review.alertsTab).toHaveAttribute("data-state", "off");
  });

  test("clicking Motion flips data-state", async ({ frigateApp }) => {
    await frigateApp.goto("/review");
    const review = new ReviewPage(frigateApp.page, !frigateApp.isMobile);
    await expect(review.alertsTab).toBeVisible({ timeout: 10_000 });
    await review.motionTab.click();
    await expect(review.motionTab).toHaveAttribute("data-state", "on");
  });

  test("switching back to Alerts works", async ({ frigateApp }) => {
    await frigateApp.goto("/review");
    const review = new ReviewPage(frigateApp.page, !frigateApp.isMobile);
    await review.detectionsTab.click();
    await expect(review.detectionsTab).toHaveAttribute("data-state", "on");
    await review.alertsTab.click();
    await expect(review.alertsTab).toHaveAttribute("data-state", "on");
  });

  test("switching tabs updates active data-state (client-side filter)", async ({
    frigateApp,
  }) => {
    // The severity tabs filter the already-fetched review data client-side;
    // they do not trigger a new /api/review network request. This test
    // verifies the state-change assertion that the tab switch takes effect.
    await frigateApp.goto("/review");
    const review = new ReviewPage(frigateApp.page, !frigateApp.isMobile);
    await expect(review.alertsTab).toBeVisible({ timeout: 10_000 });
    await expect(review.alertsTab).toHaveAttribute("data-state", "on");
    await review.detectionsTab.click();
    await expect(review.detectionsTab).toHaveAttribute("data-state", "on");
    await expect(review.alertsTab).toHaveAttribute("data-state", "off");
  });
});

test.describe("Review — filters (desktop) @critical", () => {
  test.skip(
    ({ frigateApp }) => frigateApp.isMobile,
    "Filter bar differs on mobile",
  );

  test("Cameras popover lists configured camera names", async ({
    frigateApp,
  }) => {
    await frigateApp.goto("/review");
    const review = new ReviewPage(frigateApp.page, true);
    await expect(review.camerasFilterTrigger).toBeVisible({ timeout: 5_000 });
    await review.camerasFilterTrigger.click();
    await expect(review.filterOverlay).toBeVisible({ timeout: 3_000 });
    await expect(frigateApp.page.getByText("Front Door")).toBeVisible();
  });

  test("closing the Cameras popover with Escape leaves body interactive", async ({
    frigateApp,
  }) => {
    // Migrated from radix-overlay-regressions.spec.ts.
    await frigateApp.goto("/review");
    const review = new ReviewPage(frigateApp.page, true);
    await review.camerasFilterTrigger.click();
    await expect(review.filterOverlay).toBeVisible({ timeout: 3_000 });
    await frigateApp.page.keyboard.press("Escape");
    await expect(review.filterOverlay).not.toBeVisible({ timeout: 3_000 });
    await waitForBodyInteractive(frigateApp.page);
    await expectBodyInteractive(frigateApp.page);
  });

  test("Labels are shown inside the General Filter dialog", async ({
    frigateApp,
  }) => {
    // Labels are surfaced inside the "Filter" button's GeneralFilterContent
    // dialog, not as a standalone top-level button. We open that dialog and
    // confirm labels from the camera config are listed there.
    await frigateApp.goto("/review");
    const filterBtn = frigateApp.page
      .getByRole("button", { name: /^filter$/i })
      .first();
    await expect(filterBtn).toBeVisible({ timeout: 5_000 });
    await filterBtn.click();

    const overlay = frigateApp.page.locator(
      "[data-radix-popper-content-wrapper], [role='dialog']",
    );
    await expect(overlay.first()).toBeVisible({ timeout: 3_000 });
    // The default mock config for front_door tracks "person"
    await expect(overlay.first().getByText(/person/i)).toBeVisible();
    await frigateApp.page.keyboard.press("Escape");
  });

  test("Zones popover lists configured zones inside the General Filter dialog", async ({
    frigateApp,
  }) => {
    // Override config to guarantee a known zone on front_door.
    await frigateApp.installDefaults({
      config: {
        cameras: {
          front_door: {
            zones: {
              front_yard: { coordinates: "0.1,0.1,0.9,0.1,0.9,0.9,0.1,0.9" },
            },
          },
        },
      },
    });
    await frigateApp.goto("/review");
    const filterBtn = frigateApp.page
      .getByRole("button", { name: /^filter$/i })
      .first();
    await expect(filterBtn).toBeVisible({ timeout: 5_000 });
    await filterBtn.click();

    const overlay = frigateApp.page.locator(
      "[data-radix-popper-content-wrapper], [role='dialog']",
    );
    await expect(overlay.first()).toBeVisible({ timeout: 3_000 });
    await expect(overlay.first().getByText(/front.?yard/i)).toBeVisible();
    await frigateApp.page.keyboard.press("Escape");
  });

  test("Calendar trigger opens a date picker popover", async ({
    frigateApp,
  }) => {
    await frigateApp.goto("/review");
    const review = new ReviewPage(frigateApp.page, true);
    await expect(review.calendarTrigger).toBeVisible({ timeout: 5_000 });
    await review.calendarTrigger.click();

    // react-day-picker v9 renders a role="grid" calendar with day cells
    // as buttons inside gridcells (e.g. "Wednesday, April 1st, 2026").
    // The calendar is placed directly in the DOM (not always inside a
    // Radix popper wrapper), so scope by the grid role instead.
    const calendarGrid = frigateApp.page.locator('[role="grid"]').first();
    await expect(calendarGrid).toBeVisible({ timeout: 3_000 });
    const dayButton = calendarGrid.locator('[role="gridcell"] button').first();
    await expect(dayButton).toBeVisible({ timeout: 3_000 });
    await frigateApp.page.keyboard.press("Escape");
  });

  test("Show Reviewed switch flips its checked state", async ({
    frigateApp,
  }) => {
    // "Show Reviewed" is a Radix Switch (role=switch), not a button.
    // It filters review data client-side; it does not trigger a new
    // /api/review network request. Verify the switch state toggles.
    await frigateApp.goto("/review");
    const showReviewedSwitch = frigateApp.page.getByRole("switch", {
      name: /show reviewed/i,
    });
    await expect(showReviewedSwitch).toBeVisible({ timeout: 5_000 });

    // Record initial checked state and click to toggle
    const initialChecked =
      await showReviewedSwitch.getAttribute("aria-checked");
    await showReviewedSwitch.click();
    const flippedChecked = initialChecked === "true" ? "false" : "true";
    await expect(showReviewedSwitch).toHaveAttribute(
      "aria-checked",
      flippedChecked,
    );
  });
});

test.describe("Review — timeline (desktop) @critical", () => {
  test.skip(
    ({ frigateApp }) => frigateApp.isMobile,
    "Timeline not shown on mobile",
  );

  test("timeline renders time markers", async ({ frigateApp }) => {
    await frigateApp.goto("/review");
    await expect
      .poll(
        async () => (await frigateApp.page.textContent("#pageRoot")) ?? "",
        { timeout: 10_000 },
      )
      .toMatch(/[AP]M|\d+:\d+/);
  });
});

test.describe("Review — mobile @critical @mobile", () => {
  test.skip(({ frigateApp }) => !frigateApp.isMobile, "Mobile-only");

  test("severity tabs render on mobile", async ({ frigateApp }) => {
    await frigateApp.goto("/review");
    const review = new ReviewPage(frigateApp.page, false);
    await expect(review.alertsTab).toBeVisible({ timeout: 10_000 });
    await expect(review.detectionsTab).toBeVisible();
  });

  test("back navigation returns to Live", async ({ frigateApp }) => {
    await frigateApp.goto("/");
    const base = new BasePage(frigateApp.page, false);
    await base.navigateTo("/review");
    await expect(frigateApp.page).toHaveURL(/\/review/);
    await base.navigateTo("/");
    await expect(frigateApp.page).toHaveURL(/\/$/);
  });
});

test.describe("Review select all @high @mobile", () => {
  // Three unreviewed alerts so that selecting one item leaves more to select.
  const now = Date.now() / 1000;
  const selectAllReviews = Array.from({ length: 3 }, (_, i) => ({
    id: `select-all-review-${i}`,
    camera: "front_door",
    start_time: now - 600 - i * 300,
    end_time: now - 580 - i * 300,
    has_been_reviewed: false,
    severity: "alert",
    thumb_path: `/clips/front_door/select-all-review-${i}-thumb.jpg`,
    data: {
      audio: [],
      detections: [`person-${i}`],
      objects: ["person"],
      sub_labels: [],
      significant_motion_areas: [],
      zones: ["front_yard"],
    },
  }));

  test.beforeEach(async ({ frigateApp }) => {
    await frigateApp.page.route(/\/api\/review(\?|$)/, (route) =>
      route.fulfill({ json: selectAllReviews }),
    );
    await frigateApp.page.route(/\/api\/review\/summary/, (route) =>
      route.fulfill({
        json: {
          last24Hours: {
            reviewed_alert: 0,
            reviewed_detection: 0,
            total_alert: selectAllReviews.length,
            total_detection: 0,
          },
        },
      }),
    );
  });

  test("mobile action group selects every review item", async ({
    frigateApp,
  }) => {
    test.skip(!frigateApp.isMobile, "Mobile-only");

    await frigateApp.goto("/review");
    const review = new ReviewPage(frigateApp.page, false);
    const thumbnail = review.reviewItems.first().locator("img").first();
    await expect(thumbnail).toBeVisible({ timeout: 10_000 });

    // The mobile project uses an iOS user agent, where a long press
    // (touchstart held past the use-contextmenu delay) starts selection.
    await thumbnail.dispatchEvent("touchstart");
    await expect(frigateApp.page.getByText(/1.*selected/i)).toBeVisible({
      timeout: 5_000,
    });

    const selectAll = frigateApp.page.getByText("All", { exact: true });
    await expect(selectAll).toBeVisible();
    await selectAll.click();

    await expect(frigateApp.page.getByText(/3.*selected/i)).toBeVisible();
    // Nothing is left to select, so the control goes away.
    await expect(selectAll).toHaveCount(0);
  });

  test("desktop action group has no select all control", async ({
    frigateApp,
  }) => {
    test.skip(frigateApp.isMobile, "Desktop-only");

    await frigateApp.goto("/review");
    const review = new ReviewPage(frigateApp.page, true);
    await expect(review.reviewItems.first()).toBeVisible({ timeout: 10_000 });

    // PreviewThumbnailPlayer reads e.metaKey to start multi-select.
    await review.reviewItems.first().click({ modifiers: ["Meta"] });
    await expect(frigateApp.page.getByText(/1.*selected/i)).toBeVisible({
      timeout: 5_000,
    });

    await expect(frigateApp.page.getByText("All", { exact: true })).toHaveCount(
      0,
    );
  });
});

test.describe("Review delete confirmation (desktop) @high", () => {
  test.beforeEach(async ({ frigateApp }) => {
    test.skip(frigateApp.isMobile, "Desktop-only");

    await frigateApp.goto("/review");
    const review = new ReviewPage(frigateApp.page, true);
    await expect(review.reviewItems.first()).toBeVisible({ timeout: 10_000 });
    await review.reviewItems.first().click({ modifiers: ["Meta"] });
    await expect(frigateApp.page.getByText(/1.*selected/i)).toBeVisible();
  });

  function trackDeletes(frigateApp: { page: import("@playwright/test").Page }) {
    const deletes: string[] = [];
    frigateApp.page.on("request", (request) => {
      if (request.url().includes("/api/reviews/delete")) {
        deletes.push(request.url());
      }
    });
    return deletes;
  }

  test("a Shift release that never reached the page still asks to confirm", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const deletes = trackDeletes(frigateApp);
    const deleteButton = page.getByRole("button", {
      name: "Delete",
      exact: true,
    });

    // A synthetic keydown leaves Playwright's own modifier state untouched,
    // so the later click carries no Shift, like a release in another window.
    await page.evaluate(() =>
      document.dispatchEvent(
        new KeyboardEvent("keydown", { key: "Shift", shiftKey: true }),
      ),
    );
    await expect(deleteButton).toHaveText("Delete Now");
    await page.evaluate(() => window.dispatchEvent(new Event("blur")));
    await expect(deleteButton).toHaveText("Delete");

    await deleteButton.click();
    await expect(page.getByRole("alertdialog")).toBeVisible();
    expect(deletes).toHaveLength(0);
  });

  test("Shift pressed while an input has focus still asks to confirm", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const deletes = trackDeletes(frigateApp);
    const deleteButton = page.getByRole("button", {
      name: "Delete",
      exact: true,
    });

    // The keyboard listener ignores keys typed into inputs, so the button
    // keeps reading "Delete" while Shift is down.
    await page.evaluate(() => {
      const input = document.createElement("input");
      document.body.appendChild(input);
      input.focus();
    });
    await page.keyboard.down("Shift");
    await expect(deleteButton).toHaveText("Delete");
    await deleteButton.click();
    await page.keyboard.up("Shift");

    await expect(page.getByRole("alertdialog")).toBeVisible();
    expect(deletes).toHaveLength(0);
  });

  test("Shift+click deletes without the dialog", async ({ frigateApp }) => {
    const page = frigateApp.page;
    const deleteButton = page.getByRole("button", {
      name: "Delete",
      exact: true,
    });

    await page.keyboard.down("Shift");
    await expect(deleteButton).toHaveText("Delete Now");
    const deleteRequest = page.waitForRequest("**/api/reviews/delete");
    await deleteButton.click();
    await page.keyboard.up("Shift");

    await deleteRequest;
    await expect(page.getByRole("alertdialog")).toHaveCount(0);
  });
});

test.describe("Review card delete confirmation (desktop) @high", () => {
  test("the menu label follows Shift pressed after it opens", async ({
    frigateApp,
  }) => {
    test.skip(frigateApp.isMobile, "Desktop-only");
    const page = frigateApp.page;
    const now = Math.floor(Date.now() / 1000);
    await page.route(/\/api\/review(\?|$)/, (route) =>
      route.fulfill({
        json: [
          {
            id: "card-review",
            camera: "front_door",
            start_time: now - 900,
            end_time: now - 880,
            has_been_reviewed: false,
            severity: "alert",
            thumb_path: "/clips/front_door/card-review-thumb.jpg",
            data: {
              audio: [],
              detections: ["person-1"],
              objects: ["person"],
              sub_labels: [],
              significant_motion_areas: [],
              zones: [],
            },
          },
        ],
      }),
    );
    await page.route("**/api/*/recordings**", (route) =>
      route.fulfill({ json: [] }),
    );
    await page.route("**/api/recordings/unavailable**", (route) =>
      route.fulfill({ json: [] }),
    );

    await frigateApp.goto(`/review?timestamp=front_door_${now - 300}`);
    await page.getByLabel("Select events").click({ timeout: 15_000 });
    const card = page.locator("img[src*='card-review']").first();
    await expect(card).toBeVisible({ timeout: 10_000 });
    await card.click({ button: "right" });
    const deleteItem = page.getByRole("menuitem").last();
    await expect(deleteItem).toHaveText("Delete");

    await page.keyboard.down("Shift");
    await expect(deleteItem).toHaveText("Delete Now");
    await page.keyboard.up("Shift");
    await expect(deleteItem).toHaveText("Delete");

    await deleteItem.click();
    await expect(page.getByRole("alertdialog")).toBeVisible();
  });
});

test.describe("Review selection across severities (desktop) @high", () => {
  test("switching severity clears the selection", async ({ frigateApp }) => {
    test.skip(frigateApp.isMobile, "Desktop-only");
    const page = frigateApp.page;

    await frigateApp.goto("/review");
    const review = new ReviewPage(page, true);
    await expect(review.reviewItems.first()).toBeVisible({ timeout: 10_000 });
    await review.reviewItems.first().click({ modifiers: ["Meta"] });
    await expect(page.getByText(/1.*selected/i)).toBeVisible();

    await review.detectionsTab.click();
    await expect(review.detectionsTab).toHaveAttribute("data-state", "on");
    await expect(page.getByText(/1.*selected/i)).toHaveCount(0);
  });
});
