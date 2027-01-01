/**
 * Explore page tests -- HIGH tier.
 *
 * Search input, Enter submission, camera filter popover (desktop),
 * event grid rendering with mocked events, mobile filter drawer.
 *
 * DEVIATION NOTES (from original plan):
 *
 * 1. Search input: InputWithTags is only rendered when
 *    config.semantic_search.enabled is true. Tests that exercise the search
 *    input override the config accordingly, using model:"genai" (not in the
 *    JINA_EMBEDDING_MODELS list) so the page skips local model-state checks
 *    and renders without waiting for model-download WS messages.
 *
 * 2. Filter buttons (Cameras, Labels, More Filters): SearchFilterGroup is
 *    only rendered when hasExistingSearch is true. Tests navigate with a URL
 *    param (?labels=person) to surface the filter bar.
 *
 * 3. Cameras button: accessible name is "Cameras Filter" (aria-label), not
 *    "All Cameras" (inner text). Use getByLabel("Cameras Filter").
 *
 * 4. Labels: button accessible name is "Labels" (aria-label). With
 *    ?labels=person, the text shows "Person" rather than "All Labels".
 *    Use getByLabel("Labels").
 *
 * 5. Sub-labels / Zones: These live inside the "More Filters" dialog
 *    (SearchFilterDialog), not as standalone top-level buttons. The Zones
 *    test opens "More Filters" and asserts zone content from config.
 *
 * 6. similarity_search_id URL param: This param does not exist in the app.
 *    The correct entrypoint for similarity search is
 *    ?search_type=similarity&event_id=<id>. The test uses this URL and
 *    polls for the resulting API request.
 */

import { test, expect } from "../fixtures/frigate-test";
import { mockEmpty, mockError } from "../helpers/mock-overrides";

// Semantic search config override used by multiple tests. Using model:
// "genai" (not in JINA_EMBEDDING_MODELS) sets isGenaiEmbeddings=true, which
// skips local model-state checks and lets the page render without waiting for
// individual model download WS messages. The WS mocker returns a completed
// reindexState so !reindexState is false and the loading gate clears.
const SEMANTIC_SEARCH_CONFIG = {
  semantic_search: { enabled: true, model: "genai" },
} as const;

// ---------------------------------------------------------------------------
// Search input (semantic_search must be enabled)
// ---------------------------------------------------------------------------

test.describe("Explore — search @high", () => {
  test("search input accepts text and clears", async ({ frigateApp }) => {
    // Enable semantic search so InputWithTags renders.
    await frigateApp.installDefaults({ config: SEMANTIC_SEARCH_CONFIG });
    await frigateApp.goto("/explore");
    const searchInput = frigateApp.page.locator("input").first();
    await expect(searchInput).toBeVisible({ timeout: 10_000 });
    await searchInput.fill("person");
    await expect(searchInput).toHaveValue("person");
    await searchInput.fill("");
    await expect(searchInput).toHaveValue("");
  });

  test("Enter submission does not crash the page", async ({ frigateApp }) => {
    await frigateApp.installDefaults({ config: SEMANTIC_SEARCH_CONFIG });
    await frigateApp.goto("/explore");
    const searchInput = frigateApp.page.locator("input").first();
    await expect(searchInput).toBeVisible({ timeout: 10_000 });
    await searchInput.fill("car in driveway");
    await searchInput.press("Enter");
    await expect(frigateApp.page.locator("#pageRoot")).toBeVisible();
  });
});

// ---------------------------------------------------------------------------
// Filter bar — desktop only
// Filter buttons appear once hasExistingSearch is true (URL params present).
// ---------------------------------------------------------------------------

test.describe("Explore — filters (desktop) @high", () => {
  test.skip(({ frigateApp }) => frigateApp.isMobile, "Desktop popovers");

  test("Cameras popover lists configured cameras", async ({ frigateApp }) => {
    // Navigate with a labels filter param so the filter bar renders.
    await frigateApp.goto("/explore?labels=person");
    // CamerasFilterButton has aria-label="Cameras Filter". Use getByLabel to
    // match against the accessible name (not the inner "All Cameras" text).
    const camerasBtn = frigateApp.page.getByLabel("Cameras Filter").first();
    await expect(camerasBtn).toBeVisible({ timeout: 10_000 });
    await camerasBtn.click();
    // DropdownMenu on desktop wraps content in data-radix-popper-content-wrapper.
    const popover = frigateApp.page.locator(
      "[data-radix-popper-content-wrapper]",
    );
    await expect(popover.first()).toBeVisible({ timeout: 3_000 });
    await expect(frigateApp.page.getByText("Front Door")).toBeVisible();
  });

  test("Labels filter lists labels from config", async ({ frigateApp }) => {
    // Navigate with an existing search so the filter bar renders.
    await frigateApp.goto("/explore?labels=person");
    // GeneralFilterButton has aria-label="Labels". With ?labels=person the
    // button text shows "Person" (the selected label), but the aria-label
    // remains "Labels".
    const labelsBtn = frigateApp.page.getByLabel("Labels").first();
    await expect(labelsBtn).toBeVisible({ timeout: 10_000 });
    await labelsBtn.click();
    // PlatformAwareDialog renders on desktop as a dropdown/popover overlay.
    const overlay = frigateApp.page.locator(
      "[data-radix-popper-content-wrapper], [role='dialog'], [data-state='open']",
    );
    await expect(overlay.first()).toBeVisible({ timeout: 3_000 });
    // "person" is already selected (it's in the URL); assert it appears in
    // the overlay content.
    await expect(overlay.first().getByText(/person/i)).toBeVisible();
    await frigateApp.page.keyboard.press("Escape");
  });

  test("Sub-labels filter renders inside More Filters dialog", async ({
    frigateApp,
  }) => {
    // Sub-labels live inside SearchFilterDialog ("More Filters" button).
    // With sub_labels mocked as [], the section still renders its heading.
    await frigateApp.page.route("**/api/sub_labels**", (route) =>
      route.fulfill({ json: [] }),
    );
    await frigateApp.goto("/explore?labels=person");
    const moreBtn = frigateApp.page.getByLabel("More Filters").first();
    await expect(moreBtn).toBeVisible({ timeout: 10_000 });
    await moreBtn.click();
    const overlay = frigateApp.page.locator(
      "[data-radix-popper-content-wrapper], [role='dialog'], [data-state='open']",
    );
    await expect(overlay.first()).toBeVisible({ timeout: 3_000 });
    // "Sub Labels" section heading always renders inside the dialog.
    await expect(
      frigateApp.page.getByText(/sub.?label/i).first(),
    ).toBeVisible();
    await frigateApp.page.keyboard.press("Escape");
  });

  test("Zones filter lists configured zones inside More Filters dialog", async ({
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
    await frigateApp.goto("/explore?labels=person");
    const moreBtn = frigateApp.page.getByLabel("More Filters").first();
    await expect(moreBtn).toBeVisible({ timeout: 10_000 });
    await moreBtn.click();
    const overlay = frigateApp.page.locator(
      "[data-radix-popper-content-wrapper], [role='dialog'], [data-state='open']",
    );
    await expect(overlay.first()).toBeVisible({ timeout: 3_000 });
    await expect(frigateApp.page.getByText(/front.?yard/i)).toBeVisible();
    await frigateApp.page.keyboard.press("Escape");
  });
});

// ---------------------------------------------------------------------------
// Content
// ---------------------------------------------------------------------------

test.describe("Explore — content @high", () => {
  test("page renders with mock events", async ({ frigateApp }) => {
    await frigateApp.goto("/explore");
    await expect(frigateApp.page.locator("#pageRoot")).toBeVisible({
      timeout: 10_000,
    });
    await expect(
      frigateApp.page.locator("#pageRoot button").first(),
    ).toBeVisible({ timeout: 10_000 });
  });

  test("empty events renders without crash", async ({ frigateApp }) => {
    await frigateApp.installDefaults({ events: [] });
    await frigateApp.goto("/explore");
    await expect(frigateApp.page.locator("#pageRoot")).toBeVisible({
      timeout: 10_000,
    });
  });

  test("no tracked objects shows the empty state", async ({ frigateApp }) => {
    await mockEmpty(frigateApp.page, "**/api/events/explore**");
    await frigateApp.goto("/explore");

    await expect(
      frigateApp.page.getByText("No Tracked Objects Found"),
    ).toBeVisible();
  });

  test.describe("failed requests", () => {
    test.use({ expectedErrors: [/500 .*\/api\/events|ERR_FAILED/] });

    test("the overview shows the error instead of the empty state", async ({
      frigateApp,
    }) => {
      await mockError(frigateApp.page, "**/api/events/explore**");
      await frigateApp.goto("/explore");

      await expect(
        frigateApp.page.getByText(
          "Error fetching tracked objects: Mocked error",
        ),
      ).toBeVisible();
      await expect(
        frigateApp.page.getByText("No Tracked Objects Found"),
      ).toHaveCount(0);
    });

    test("a search that gets no response says why", async ({ frigateApp }) => {
      await frigateApp.page.route(/\/api\/events\?/, (route) => route.abort());
      await frigateApp.goto("/explore?labels=person");

      await expect(
        frigateApp.page.getByText(
          "Error fetching tracked objects: Network Error",
        ),
      ).toBeVisible();
    });
  });

  test("search fires a /api/events request with the query", async ({
    frigateApp,
  }) => {
    await frigateApp.installDefaults({ config: SEMANTIC_SEARCH_CONFIG });
    const eventsRequests: string[] = [];
    frigateApp.page.on("request", (req) => {
      const url = req.url();
      if (/\/api\/events/.test(url)) eventsRequests.push(url);
    });
    await frigateApp.goto("/explore");
    const searchInput = frigateApp.page.locator("input").first();
    await expect(searchInput).toBeVisible({ timeout: 10_000 });

    const before = eventsRequests.length;
    await searchInput.fill("person in driveway");
    await searchInput.press("Enter");
    await expect
      .poll(() => eventsRequests.length > before, { timeout: 5_000 })
      .toBe(true);
  });
});

// ---------------------------------------------------------------------------
// Similarity search URL param
// ---------------------------------------------------------------------------

test.describe("Explore: back button @high", () => {
  test("direct visits do not show a back button", async ({ frigateApp }) => {
    await frigateApp.goto("/explore?labels=person");
    await expect(frigateApp.page.getByLabel("Labels").first()).toBeVisible({
      timeout: 10_000,
    });
    await expect(
      frigateApp.page.getByRole("button", { name: "Go back" }),
    ).toHaveCount(0);
  });
});

test.describe("Explore — similarity search (desktop) @high", () => {
  test.skip(
    ({ frigateApp }) => frigateApp.isMobile,
    "Similarity trigger is hover-based; desktop-focused",
  );

  test("URL similarity search params fetch events", async ({ frigateApp }) => {
    const eventsRequests: string[] = [];
    frigateApp.page.on("request", (req) => {
      const url = req.url();
      if (/\/api\/events/.test(url)) eventsRequests.push(url);
    });
    // The app uses search_type=similarity&event_id=<id> (not
    // similarity_search_id). This exercises the same similarity search code
    // path as clicking "Find Similar" on a thumbnail.
    // Use a valid event-id format (timestamp.fractional-alphanumeric).
    await frigateApp.goto(
      "/explore?search_type=similarity&event_id=1712412000.000000-abc123",
    );
    await expect(frigateApp.page.locator("#pageRoot")).toBeVisible({
      timeout: 10_000,
    });
    // Poll to allow any pending SWR fetch to complete and be captured.
    await expect
      .poll(() => eventsRequests.length, { timeout: 5_000 })
      .toBeGreaterThan(0);
  });
});

// ---------------------------------------------------------------------------
// Mobile
// ---------------------------------------------------------------------------

test.describe("Explore — mobile @high @mobile", () => {
  test.skip(({ frigateApp }) => !frigateApp.isMobile, "Mobile-only");

  test("search input is focusable at mobile viewport", async ({
    frigateApp,
  }) => {
    await frigateApp.installDefaults({ config: SEMANTIC_SEARCH_CONFIG });
    await frigateApp.goto("/explore");
    const searchInput = frigateApp.page.locator("input").first();
    await expect(searchInput).toBeVisible({ timeout: 10_000 });
    await searchInput.focus();
    await expect(searchInput).toBeFocused();
  });
});

// ---------------------------------------------------------------------------
// Frigate+ submission — desktop only
// The detail dialog's previous/next arrows only render on desktop.
// ---------------------------------------------------------------------------

test.describe("Explore — Frigate+ submission (desktop) @high", () => {
  test.skip(
    ({ frigateApp }) => frigateApp.isMobile,
    "Detail dialog navigation arrows are desktop-only",
  );

  test("in-flight submission does not mark the next tracked object as submitted", async ({
    frigateApp,
  }) => {
    await frigateApp.installDefaults({ config: { plus: { enabled: true } } });
    const page = frigateApp.page;

    // Hold the submission open so it is still in flight while the user moves
    // on to the next tracked object.
    let releaseSubmission: () => void = () => {};
    const submissionHeld = new Promise<void>((resolve) => {
      releaseSubmission = resolve;
    });
    let submissions = 0;
    await page.route("**/api/events/*/plus", async (route) => {
      submissions += 1;
      await submissionHeld;
      await route.fulfill({ json: { success: true } });
    });

    await frigateApp.goto("/explore?labels=person");

    const firstResult = page.locator("[data-start]").first();
    await expect(firstResult).toBeVisible({ timeout: 10_000 });
    await firstResult.click();

    // The label being confirmed is rendered in a <code> tag inside the
    // "Is this object a <label>?" question.
    const dialog = page.getByRole("dialog");
    await expect(dialog.locator("code")).toHaveText("person");

    await dialog.getByRole("button", { name: "Yes", exact: true }).click();
    await expect.poll(() => submissions, { timeout: 5_000 }).toBe(1);

    await page.getByRole("button", { name: "Next tracked object" }).click();
    await expect(dialog.locator("code")).toHaveText("car");

    const submissionLanded = page.waitForResponse(/\/api\/events\/.*\/plus/);
    releaseSubmission();
    await submissionLanded;
    // two frames is enough for React to flush the response handler's state
    // updates, so the assertions below can't pass by racing ahead of them
    await page.evaluate(
      () =>
        new Promise((resolve) =>
          requestAnimationFrame(() => requestAnimationFrame(resolve)),
        ),
    );

    // The car was never submitted, so its question must be untouched.
    expect(submissions).toBe(1);
    await expect(dialog.getByText("Submitted")).toHaveCount(0);
    await expect(
      dialog.getByRole("button", { name: "Yes", exact: true }),
    ).toBeVisible();
  });

  test("a rate limited submission says how long to wait", async ({
    frigateApp,
  }) => {
    await frigateApp.installDefaults({ config: { plus: { enabled: true } } });
    const page = frigateApp.page;
    await page.route("**/api/events/*/plus", (route) =>
      route.fulfill({
        status: 429,
        headers: { "Retry-After": "90" },
        json: { success: false, retry_after: 90 },
      }),
    );

    await frigateApp.goto("/explore?labels=person");

    const firstResult = page.locator("[data-start]").first();
    await expect(firstResult).toBeVisible({ timeout: 10_000 });
    await firstResult.click();

    const dialog = page.getByRole("dialog");
    await dialog.getByRole("button", { name: "Yes", exact: true }).click();

    await expect(
      page.getByText(
        "Frigate+ is rate limiting requests. Try again in 1 minute, 30 seconds.",
      ),
    ).toBeVisible();
    // the object can be submitted again once the wait is over
    await expect(
      dialog.getByRole("button", { name: "Yes", exact: true }),
    ).toBeVisible();
  });
});

// ---------------------------------------------------------------------------
// Date range picker (desktop)
// ---------------------------------------------------------------------------

test.describe("Explore — date range picker (desktop) @high", () => {
  test.use({ timezoneId: "UTC" });

  // page.clock swaps in a Date whose prototype lacks the get/set methods
  // TZDate copies, so pin the time with a shim that keeps Date.prototype.
  async function pinNow(page: import("@playwright/test").Page, iso: string) {
    await page.addInitScript((fixed: number) => {
      const RealDate = Date;
      function FixedDate(...args: unknown[]) {
        if (!new.target) {
          return new RealDate(fixed).toString();
        }
        return Reflect.construct(
          RealDate,
          args.length ? args : [fixed],
          new.target,
        );
      }
      FixedDate.prototype = RealDate.prototype;
      Object.setPrototypeOf(FixedDate, RealDate);
      window.Date = Object.assign(FixedDate, {
        now: () => fixed,
      }) as unknown as DateConstructor;
    }, new Date(iso).getTime());
  }

  async function openPicker(page: import("@playwright/test").Page) {
    await page.getByLabel("Select a date to filter by").first().click();
    await expect(page.getByRole("button", { name: "Apply" })).toBeVisible();
  }

  test.beforeEach(async ({ frigateApp }) => {
    test.skip(frigateApp.isMobile, "Desktop-only");
  });

  test("Last Month on the 31st selects the previous month", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    await pinNow(page, "2026-03-31T18:00:00Z");
    await frigateApp.goto("/explore?labels=person");
    await openPicker(page);

    await expect(page.getByRole("status")).toHaveText([
      "February 2026",
      "March 2026",
    ]);

    await page.getByRole("button", { name: "Last Month" }).click();
    await page.getByRole("button", { name: "Apply" }).click();

    await expect(page).toHaveURL(/after=/);
    const params = new URL(page.url()).searchParams;
    expect(Number(params.get("after"))).toBe(Date.UTC(2026, 1, 1) / 1000);
    expect(Number(params.get("before"))).toBeGreaterThan(
      Date.UTC(2026, 1, 28) / 1000,
    );
    expect(Number(params.get("before"))).toBeLessThan(
      Date.UTC(2026, 2, 1) / 1000,
    );
  });

  test("the calendar follows the week start setting", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    await frigateApp.goto("/explore?labels=person");
    await page.evaluate(
      () =>
        new Promise<void>((resolve, reject) => {
          const request = indexedDB.open("keyval-store");
          request.onerror = () => reject(request.error);
          request.onsuccess = () => {
            const tx = request.result.transaction("keyval", "readwrite");
            tx.objectStore("keyval").put(1, "weekStartsOn:admin");
            tx.oncomplete = () => resolve();
            tx.onerror = () => reject(tx.error);
          };
        }),
    );
    await frigateApp.goto("/explore?labels=person");
    await openPicker(page);

    await expect(page.locator('th[scope="col"]').first()).toHaveAttribute(
      "aria-label",
      "Monday",
    );
  });

  test("Reset clears the range and keeps the picker open", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    await pinNow(page, "2026-03-20T18:00:00Z");
    const after = Date.UTC(2026, 2, 2) / 1000;
    const before = Date.UTC(2026, 2, 5, 23, 59, 59) / 1000;
    await frigateApp.goto(
      `/explore?labels=person&after=${after}&before=${before}`,
    );
    await openPicker(page);

    const appliedDay = page.locator('td[data-day="2026-03-03"]');
    await expect(appliedDay).toHaveAttribute("aria-selected", "true");

    await page.getByRole("button", { name: "Reset", exact: true }).click();
    await expect(page).not.toHaveURL(/after=/);
    await expect(page.getByRole("button", { name: "Apply" })).toBeVisible();
    await expect(appliedDay).not.toHaveAttribute("aria-selected", "true");
  });
});

// ---------------------------------------------------------------------------
// Search state in the URL (desktop)
// ---------------------------------------------------------------------------

test.describe("Explore — search state in the URL (desktop) @high", () => {
  test.beforeEach(async ({ frigateApp }) => {
    test.skip(frigateApp.isMobile, "Desktop-only");
    await frigateApp.installDefaults({ config: SEMANTIC_SEARCH_CONFIG });
  });

  test("Back and Forward restore each search", async ({ frigateApp }) => {
    const page = frigateApp.page;
    await frigateApp.goto("/explore");
    const searchInput = page.locator("input").first();
    await expect(searchInput).toBeVisible({ timeout: 10_000 });

    for (const query of ["cat", "dog"]) {
      await searchInput.fill(query);
      await searchInput.press("Enter");
      await expect(page).toHaveURL(new RegExp(`query=${query}`));
    }

    await page.goBack();
    await expect(page).toHaveURL(/query=cat/);
    await expect(searchInput).toHaveValue("cat");

    await page.goForward();
    await expect(page).toHaveURL(/query=dog/);
    await expect(searchInput).toHaveValue("dog");

    await page.goBack();
    await page.goBack();
    await expect(page).not.toHaveURL(/query=/);
    await expect(searchInput).toHaveValue("");
  });

  test("a time range from the URL is one filter", async ({ frigateApp }) => {
    const page = frigateApp.page;
    await frigateApp.goto("/explore?time_range=00:00,06:00");
    const searchInput = page.locator("input").first();
    await expect(searchInput).toBeVisible({ timeout: 10_000 });

    // filter chips show while the search input has focus
    await searchInput.click();
    const chip = page.locator("span.rounded-full", { hasText: "Time Range" });
    await expect(chip).toBeVisible();
    await expect(chip).toHaveCount(1);

    await chip.getByRole("button").click();
    await expect(page).not.toHaveURL(/time_range/);
  });

  test("typed filter values are matched literally", async ({ frigateApp }) => {
    const page = frigateApp.page;
    await page.route("**/api/sub_labels**", (route) =>
      route.fulfill({ json: ["a(b"] }),
    );
    await frigateApp.goto("/explore");
    const searchInput = page.locator("input").first();
    await expect(searchInput).toBeVisible({ timeout: 10_000 });

    await searchInput.pressSequentially("sub_labels:a(b ");
    await expect
      .poll(() => new URL(page.url()).searchParams.get("sub_labels"))
      .toBe("a(b");
    await expect(searchInput).toHaveValue("");
  });

  test("Enter completes a typed filter instead of searching for it", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    await frigateApp.goto("/explore");
    const searchInput = page.locator("input").first();
    await expect(searchInput).toBeVisible({ timeout: 10_000 });

    await searchInput.pressSequentially("min_score:80");
    await searchInput.press("Enter");
    await expect
      .poll(() => new URL(page.url()).searchParams.get("min_score"))
      .toBe("0.8");
    expect(new URL(page.url()).searchParams.has("query")).toBe(false);
    await expect(searchInput).toHaveValue("");
  });

  test("retyping a number filter that is already set keeps the page", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    await frigateApp.goto("/explore");
    const searchInput = page.locator("input").first();
    await expect(searchInput).toBeVisible({ timeout: 10_000 });

    await searchInput.pressSequentially("min_score:80 ");
    await expect
      .poll(() => new URL(page.url()).searchParams.get("min_score"))
      .toBe("0.8");
    await searchInput.pressSequentially("min_score:");
    await expect(searchInput).toHaveValue("min_score:");
    await expect(page.getByText("This page stopped working")).toHaveCount(0);
  });

  test("More Filters Reset clears submitted and keeps the search", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    await frigateApp.goto(
      "/explore?has_snapshot=0&is_submitted=1&search_type=thumbnail&query=cat",
    );
    const moreFilters = page.getByLabel("More Filters").first();
    await expect(moreFilters).toHaveClass(/bg-selected/, { timeout: 10_000 });

    await moreFilters.click();
    await page.getByRole("button", { name: "Reset" }).last().click();
    await page.getByRole("button", { name: "Apply" }).last().click();

    await expect(page).not.toHaveURL(/is_submitted|has_snapshot/);
    await expect(page).toHaveURL(/search_type=thumbnail/);
    await expect(page).toHaveURL(/query=cat/);
  });
});
