/**
 * System page tests -- MEDIUM tier (promoted to cover migrated
 * RestartDialog test from radix-overlay-regressions.spec.ts).
 *
 * Tab switching, version + last-refreshed display, and the
 * RestartDialog cancel flow.
 */

import { test, expect, FrigateApp } from "../fixtures/frigate-test";
import {
  expectBodyInteractive,
  waitForBodyInteractive,
} from "../helpers/overlay-interaction";
import { systemTab } from "../helpers/system-tabs";

async function selectTab(frigateApp: FrigateApp, name: string) {
  const kebab = frigateApp.page.getByLabel("Show all tabs");

  if (frigateApp.isMobile && (await kebab.isVisible())) {
    await kebab.click();
    await frigateApp.page
      .locator(`[aria-label="Select ${name}" i]:not([inert] *)`)
      .last()
      .click();
    return;
  }

  await systemTab(frigateApp, name).click();
}

async function expectTabActive(frigateApp: FrigateApp, name: string) {
  await expect(systemTab(frigateApp, name)).toHaveAttribute(
    "data-state",
    "on",
    {
      timeout: 5_000,
    },
  );
}

test.describe("System — tabs @medium", () => {
  test("general tab is active by default via #general hash", async ({
    frigateApp,
  }) => {
    await frigateApp.goto("/system#general");
    await expect(systemTab(frigateApp, "general")).toHaveAttribute(
      "data-state",
      "on",
      { timeout: 15_000 },
    );
    if (!frigateApp.isMobile) {
      await expect(systemTab(frigateApp, "storage")).toBeVisible();
      await expect(systemTab(frigateApp, "cameras")).toBeVisible();
    }
  });

  test("Storage tab activates and deactivates General", async ({
    frigateApp,
  }) => {
    await frigateApp.goto("/system#general");
    await expect(systemTab(frigateApp, "general")).toHaveAttribute(
      "data-state",
      "on",
      { timeout: 15_000 },
    );
    await selectTab(frigateApp, "storage");
    await expectTabActive(frigateApp, "storage");
    await expect(systemTab(frigateApp, "general")).toHaveAttribute(
      "data-state",
      "off",
    );
  });

  test("Cameras tab activates", async ({ frigateApp }) => {
    await frigateApp.goto("/system#general");
    await expect(systemTab(frigateApp, "general")).toHaveAttribute(
      "data-state",
      "on",
      { timeout: 15_000 },
    );
    await selectTab(frigateApp, "cameras");
    await expectTabActive(frigateApp, "cameras");
  });

  test.describe("failed camera probe", () => {
    test.use({ expectedErrors: [/ERR_FAILED/] });

    test("says the camera couldn't be probed", async ({ frigateApp }) => {
      await frigateApp.page.route("**/api/ffprobe**", (route) => route.abort());
      await frigateApp.goto("/system#cameras");
      await frigateApp.page
        .locator("button > svg.cursor-pointer")
        .first()
        .click();

      await expect(
        frigateApp.page
          .getByText("Unable to probe camera: Network Error")
          .first(),
      ).toBeVisible();
    });
  });

  test("general tab shows version and last-refreshed", async ({
    frigateApp,
  }) => {
    await frigateApp.goto("/system#general");
    await expect(systemTab(frigateApp, "general")).toHaveAttribute(
      "data-state",
      "on",
      { timeout: 15_000 },
    );
    await expect(frigateApp.page.getByText("0.15.0-test")).toBeVisible();

    if (frigateApp.isMobile) {
      // the "Last refreshed" label is dropped on mobile so the timestamp
      // clears the centered logo
      await expect(frigateApp.page.getByText(/Last refreshed/)).toHaveCount(0);
      await expect(frigateApp.page.getByText(/Just now|ago/)).toBeVisible();
    } else {
      await expect(frigateApp.page.getByText(/Last refreshed/)).toBeVisible();
    }
  });

  test("storage tab renders content after switching", async ({
    frigateApp,
  }) => {
    await frigateApp.goto("/system#general");
    await expect(systemTab(frigateApp, "general")).toHaveAttribute(
      "data-state",
      "on",
      { timeout: 15_000 },
    );
    await selectTab(frigateApp, "storage");
    await expectTabActive(frigateApp, "storage");
    // On desktop, tab buttons render text labels so the word "storage"
    // always appears in #pageRoot after switching. On mobile, tabs are
    // icon-only, so we verify the general-tab content disappears instead
    // (the storage tab's metrics section is hidden but general is gone).
    if (!frigateApp.isMobile) {
      await expect
        .poll(
          async () => (await frigateApp.page.textContent("#pageRoot")) ?? "",
          { timeout: 10_000 },
        )
        .toMatch(/storage|mount|disk|used|free/i);
    } else {
      // Mobile: tab activation (data-state "on") already asserted above.
      // Additionally confirm general tab is no longer the active tab.
      await expect(systemTab(frigateApp, "general")).toHaveAttribute(
        "data-state",
        "off",
        { timeout: 5_000 },
      );
    }
  });

  test("cameras tab renders each configured camera", async ({ frigateApp }) => {
    await frigateApp.goto("/system#general");
    await expect(systemTab(frigateApp, "general")).toHaveAttribute(
      "data-state",
      "on",
      { timeout: 15_000 },
    );
    await selectTab(frigateApp, "cameras");
    await expectTabActive(frigateApp, "cameras");
    // Cameras tab lists every camera from config/stats. The default
    // mock has front_door, backyard, garage.
    for (const cam of ["front_door", "backyard", "garage"]) {
      await expect(
        frigateApp.page
          .getByText(new RegExp(cam.replace("_", ".?"), "i"))
          .first(),
      ).toBeVisible({ timeout: 10_000 });
    }
  });

  test("enrichments tab renders when semantic search is enabled", async ({
    frigateApp,
  }) => {
    // Override config to guarantee the enrichments tab is present.
    // System.tsx shows the tab when semantic_search.enabled === true.
    await frigateApp.installDefaults({
      config: { semantic_search: { enabled: true } },
    });
    await frigateApp.goto("/system#general");
    await expect(systemTab(frigateApp, "general")).toHaveAttribute(
      "data-state",
      "on",
      { timeout: 15_000 },
    );
    await selectTab(frigateApp, "enrichments");
    await expectTabActive(frigateApp, "enrichments");
  });
});

test.describe("System — RestartDialog @medium", () => {
  test.skip(
    ({ frigateApp }) => frigateApp.isMobile,
    "Sidebar menu is desktop-only",
  );

  test("cancelling restart leaves body interactive", async ({ frigateApp }) => {
    // Migrated from radix-overlay-regressions.spec.ts.
    await frigateApp.goto("/");

    const sidebarTriggers = frigateApp.page
      .locator('[role="complementary"] [aria-haspopup="menu"]')
      .or(frigateApp.page.locator('aside [aria-haspopup="menu"]'));
    const triggerCount = await sidebarTriggers.count();
    expect(triggerCount).toBeGreaterThan(0);

    let opened = false;
    for (let i = 0; i < triggerCount; i++) {
      const trigger = sidebarTriggers.nth(i);
      await trigger.click().catch(() => {});
      const restartItem = frigateApp.page
        .getByRole("menuitem", { name: /restart/i })
        .first();
      const visible = await expect(restartItem)
        .toBeVisible({ timeout: 300 })
        .then(() => true)
        .catch(() => false);
      if (visible) {
        await restartItem.click();
        opened = true;
        break;
      }
      await frigateApp.page.keyboard.press("Escape").catch(() => {});
    }
    expect(opened).toBe(true);

    const cancel = frigateApp.page.getByRole("button", { name: /cancel/i });
    await expect(cancel).toBeVisible({ timeout: 3_000 });
    await cancel.click();

    await waitForBodyInteractive(frigateApp.page);
    await expectBodyInteractive(frigateApp.page);

    const postCancelTrigger = sidebarTriggers.first();
    await postCancelTrigger.click();
    await expect(
      frigateApp.page
        .locator('[role="menu"], [data-radix-menu-content]')
        .first(),
    ).toBeVisible({ timeout: 3_000 });
  });
});

test.describe("System — mobile @medium @mobile", () => {
  test.skip(({ frigateApp }) => !frigateApp.isMobile, "Mobile-only");

  test("tabs render at mobile viewport", async ({ frigateApp }) => {
    await frigateApp.goto("/system#general");
    await expect(systemTab(frigateApp, "general")).toBeVisible({
      timeout: 15_000,
    });
  });

  test("switching tabs works at mobile viewport", async ({ frigateApp }) => {
    await frigateApp.goto("/system#general");
    await expect(systemTab(frigateApp, "general")).toHaveAttribute(
      "data-state",
      "on",
      { timeout: 15_000 },
    );
    await selectTab(frigateApp, "storage");
    await expectTabActive(frigateApp, "storage");
  });

  test("header controls leave the logo uncovered on a narrow phone", async ({
    frigateApp,
  }) => {
    await frigateApp.goto("/system#general");
    await expect(systemTab(frigateApp, "general")).toHaveAttribute(
      "data-state",
      "on",
      { timeout: 15_000 },
    );
    await frigateApp.page.setViewportSize({ width: 320, height: 740 });

    const logo = frigateApp.page.locator("svg.fill-current").first();
    const kebab = frigateApp.page.getByLabel("Show all tabs");
    await expect(kebab).toBeVisible();
    const tabs = kebab.locator("..");
    const refreshed = frigateApp.page.getByText(/Just now|ago/);

    const logoBox = await logo.boundingBox();
    const tabsBox = await tabs.boundingBox();
    const refreshedBox = await refreshed.boundingBox();

    expect(tabsBox!.x + tabsBox!.width).toBeLessThanOrEqual(logoBox!.x + 1);
    expect(refreshedBox!.x).toBeGreaterThanOrEqual(logoBox!.x + logoBox!.width);

    // the tabs that do not fit stay reachable through the kebab
    await selectTab(frigateApp, "cameras");
    await expectTabActive(frigateApp, "cameras");
    await expect(frigateApp.page.getByLabel("Show less")).toHaveCount(0);
  });
});
