/**
 * Live page tests -- CRITICAL tier.
 *
 * Dashboard grid, single-camera controls, feature toggles (with WS
 * frame assertions), context menu, birdseye, and mobile layout.
 * Also absorbs the PTZ preset-dropdown regression tests from the
 * now-deleted ptz-overlay.spec.ts.
 */

import { test, expect } from "../fixtures/frigate-test";
import { LivePage } from "../pages/live.page";
import { installWsFrameCapture, waitForWsFrame } from "../helpers/ws-frames";
import {
  expectBodyInteractive,
  waitForBodyInteractive,
} from "../helpers/overlay-interaction";
import { adminProfile } from "../fixtures/mock-data/profile";

const VAHTA_CAMERAS = ["front_door", "garage", "backyard"];
const PTZ_CAMERA = "front_door";
const PRESET_NAMES = ["home", "driveway", "front_porch"];

test.describe("Live Dashboard @critical", () => {
  test("vahta role opens the live UI across the viewport", async ({
    frigateApp,
  }) => {
    test.skip(frigateApp.isMobile, "Desktop shell has the navigation sidebar");
    await frigateApp.installDefaults({
      config: {
        auth: { roles: { night_vahta: VAHTA_CAMERAS } },
      },
      profile: adminProfile({
        role: "night_vahta",
        allowed_cameras: VAHTA_CAMERAS,
      }),
    });
    await frigateApp.goto("/");

    const livePage = frigateApp.page.getByTestId("live-page");
    await expect(livePage).toHaveCSS("position", "fixed");
    await expect(livePage).toHaveCSS("inset", "0px");

    const bounds = await livePage.boundingBox();
    const viewport = frigateApp.page.viewportSize();
    expect(bounds).toEqual({
      x: 0,
      y: 0,
      width: viewport?.width,
      height: viewport?.height,
    });
  });

  test("every configured camera renders on the dashboard", async ({
    frigateApp,
  }) => {
    await frigateApp.goto("/");
    const live = new LivePage(frigateApp.page, !frigateApp.isMobile);
    for (const cam of ["front_door", "backyard", "garage"]) {
      await expect(live.cameraCard(cam)).toBeVisible({ timeout: 10_000 });
    }
  });

  test("clicking a camera card opens the single-camera view via hash", async ({
    frigateApp,
  }) => {
    await frigateApp.goto("/");
    const live = new LivePage(frigateApp.page, !frigateApp.isMobile);
    await live.cameraCard("front_door").first().click({ timeout: 10_000 });
    await expect(frigateApp.page).toHaveURL(/#front_door/);
  });

  test("a camera with one stream can retry after repeated MSE startup failures", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await frigateApp.api.install({
      config: {
        go2rtc: { streams: { front_door: ["rtsp://camera/front_door"] } },
      },
    });
    let attempts = 0;
    await page.routeWebSocket("**/live/mse/api/ws?src=front_door", (socket) => {
      attempts++;
      socket.onMessage(() => socket.close());
    });
    await frigateApp.goto("/#front_door");
    const retry = page.getByRole("button", { name: "Retry", exact: true });
    await expect(retry).toBeVisible({ timeout: 15000 });
    expect(attempts).toBe(4);
    await retry.click();
    await expect.poll(() => attempts).toBeGreaterThan(4);
    await expect(retry).toBeHidden();
  });

  test("birdseye route renders without crash", async ({ frigateApp }) => {
    await frigateApp.goto("/#birdseye");
    await expect(frigateApp.page.locator("body")).toBeVisible();
    await expect(frigateApp.page.locator("#pageRoot")).toBeVisible();
  });

  test("empty group shows fallback content", async ({ frigateApp }) => {
    await frigateApp.page.goto("/?group=nonexistent");
    await frigateApp.page.waitForSelector("#pageRoot", { timeout: 10_000 });
    await expect(frigateApp.page.locator("#pageRoot")).toBeVisible();
  });
});

test.describe("Live Single Camera — desktop controls @critical", () => {
  test.skip(
    ({ frigateApp }) => frigateApp.isMobile,
    "Desktop-only header controls",
  );

  test("single-camera view shows Back and History buttons", async ({
    frigateApp,
  }) => {
    await frigateApp.goto("/#front_door");
    const live = new LivePage(frigateApp.page, true);
    await expect(live.backButton).toBeVisible({ timeout: 5_000 });
    await expect(live.historyButton).toBeVisible();
  });

  test("grid keeps its MSE connection behind a camera but pauses in a hidden tab", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await frigateApp.api.install({
      config: {
        go2rtc: {
          streams: { sub: ["rtsp://camera/sub"], main: ["rtsp://camera/main"] },
        },
        cameras: {
          front_door: {
            live: { streams: { front_door: "sub", detail: "main" } },
          },
        },
      },
    });
    const opened = { sub: 0, main: 0 };
    const closed = { sub: 0, main: 0 };
    for (const name of ["sub", "main"] as const) {
      await page.routeWebSocket(`**/live/mse/api/ws?src=${name}`, (socket) => {
        opened[name]++;
        socket.onClose(() => {
          closed[name]++;
        });
      });
    }
    const setHidden = (hidden: boolean) =>
      page.evaluate((hidden) => {
        Object.defineProperties(document, {
          hidden: { configurable: true, value: hidden },
          visibilityState: {
            configurable: true,
            value: hidden ? "hidden" : "visible",
          },
        });
        document.dispatchEvent(
          new Event("visibilitychange", { bubbles: true }),
        );
      }, hidden);

    await frigateApp.goto("/");
    const card = new LivePage(page, true).cameraCard("front_door").first();
    const detail = page.getByTestId("live-camera-view");
    await expect.poll(() => opened.sub).toBe(1);
    await card.click();
    await expect.poll(() => opened.main).toBe(1);
    await expect(card).toBeHidden();
    await detail.click({ button: "right" });
    await expect(card).toBeVisible();
    await expect.poll(() => closed.main).toBe(1);
    expect(closed.sub).toBe(0);
    expect(opened.sub).toBe(1);

    await card.click();
    await expect.poll(() => opened.main).toBe(2);
    await setHidden(true);
    await expect.poll(() => closed).toEqual({ sub: 1, main: 2 });
    await setHidden(false);
    await expect.poll(() => opened).toEqual({ sub: 2, main: 3 });
  });

  test("grid snapshot is rotated on return while the live stream is pending", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await frigateApp.api.install({
      config: {
        cameras: { front_door: { ui: { rotate: true } } },
        go2rtc: { streams: { front_door: ["rtsp://camera/front_door"] } },
      },
    });
    await page.routeWebSocket("**/live/mse/api/ws?src=front_door", () => {});
    await page.route("**/api/front_door/latest.webp**", (route) =>
      route.fulfill({
        contentType: "image/svg+xml",
        body: '<svg xmlns="http://www.w3.org/2000/svg" width="320" height="180"/>',
      }),
    );
    await frigateApp.goto("/");
    const card = new LivePage(page, true).cameraCard("front_door").first();
    await card.click();
    await page.getByTestId("live-camera-view").click({ button: "right" });
    const snapshot = card.locator("img").first();
    await expect(snapshot).toBeVisible();
    await expect(card.locator("video")).toBeHidden();
    const { displayed, original } = await snapshot.evaluate((image) => {
      const { width, height } = image.getBoundingClientRect();
      return {
        displayed: [Math.round(width), Math.round(height)],
        original: [image.clientWidth, image.clientHeight],
      };
    });
    expect(displayed).toEqual([original[1], original[0]]);
  });

  test("right-clicking History returns to the live camera before the grid", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await frigateApp.goto("/");
    const live = new LivePage(page, true);
    await live.cameraCard("front_door").first().click();
    await live.historyButton.click();
    const archive = page.getByTestId("recording-main-player");
    await expect(archive).toBeVisible();
    await archive.click({ button: "right" });
    await expect(page).toHaveURL(/#front_door/);
    const camera = page.getByTestId("live-camera-view");
    await expect(camera).toBeVisible();
    await camera.click({ button: "right" });
    await expect(live.cameraCard("front_door").first()).toBeVisible();
    await expect(camera).toBeHidden();
  });

  test("right-clicking the single-camera view navigates back", async ({
    frigateApp,
  }) => {
    await frigateApp.goto("/");
    const live = new LivePage(frigateApp.page, true);
    await live.cameraCard("front_door").first().click({ timeout: 10_000 });
    await expect(frigateApp.page).toHaveURL(/#front_door/);

    await frigateApp.page
      .getByTestId("live-camera-view")
      .click({ button: "right" });

    await expect(frigateApp.page).not.toHaveURL(/#front_door/);
    await expect(live.cameraCard("front_door").first()).toBeVisible();
  });

  test("feature toggles render (at least 3)", async ({ frigateApp }) => {
    await frigateApp.goto("/#front_door");
    const live = new LivePage(frigateApp.page, true);
    // Wait for the single-camera header to render before counting toggles.
    await expect(live.backButton).toBeVisible({ timeout: 5_000 });
    await expect(live.featureToggles.first()).toBeVisible({ timeout: 5_000 });
    const count = await live.featureToggles.count();
    expect(count).toBeGreaterThanOrEqual(3);
  });

  test("clicking a feature toggle sends the matching WS frame", async ({
    frigateApp,
  }) => {
    await installWsFrameCapture(frigateApp.page);
    await frigateApp.goto("/#front_door");
    const live = new LivePage(frigateApp.page, true);
    // Wait for feature toggles to render (WS camera_activity must arrive first).
    await expect(live.activeFeatureToggles.first()).toBeVisible({
      timeout: 5_000,
    });
    const activeBefore = await live.activeFeatureToggles.count();
    expect(activeBefore).toBeGreaterThan(0);

    await live.activeFeatureToggles.first().click();

    // The toggle dispatches a frame on <camera>/<feature>/set — match on
    // front_door/ prefix + /set suffix (any feature).
    await waitForWsFrame(
      frigateApp.page,
      (frame) => frame.includes("front_door/") && frame.includes("/set"),
      {
        message:
          "feature toggle should dispatch a <camera>/<feature>/set frame",
      },
    );
  });

  test("keyboard shortcut f does not crash", async ({ frigateApp }) => {
    await frigateApp.goto("/");
    await frigateApp.page.keyboard.press("f");
    await expect(frigateApp.page.locator("body")).toBeVisible();
    // Note: headless Chromium rejects fullscreen requests without a user
    // gesture, so document.fullscreenElement cannot be asserted reliably
    // in e2e. We assert the keypress doesn't crash the app; real
    // fullscreen behavior is covered by manual testing.
  });

  test("settings gear opens a dropdown with Stream/Play menu items", async ({
    frigateApp,
  }) => {
    await frigateApp.goto("/#front_door");
    // Wait for the single-camera view to render — use the Back button
    // as a deterministic marker.
    const live = new LivePage(frigateApp.page, true);
    await expect(live.backButton).toBeVisible({ timeout: 10_000 });

    // The gear icon button is the last button-like element in the
    // single-camera header. Clicking it opens a Radix dropdown.
    const gearButtons = frigateApp.page.locator("button:has(svg)");
    const count = await gearButtons.count();
    expect(count).toBeGreaterThan(0);
    await gearButtons.last().click();

    const menu = frigateApp.page
      .locator('[role="menu"], [data-radix-menu-content]')
      .first();
    await expect(menu).toBeVisible({ timeout: 3_000 });
    await frigateApp.page.keyboard.press("Escape");
    await expect(menu).not.toBeVisible({ timeout: 3_000 });
  });
});

test.describe("Live Context Menu (desktop) @critical", () => {
  test.skip(
    ({ frigateApp }) => frigateApp.isMobile,
    "Right-click is desktop-only",
  );

  test("right-click opens the context menu", async ({ frigateApp }) => {
    await frigateApp.goto("/");
    const live = new LivePage(frigateApp.page, true);
    const menu = await live.openContextMenuOn("front_door");
    await expect(menu).toBeVisible({ timeout: 5_000 });
  });

  test("right-click is disabled on the grid for vahta roles", async ({
    frigateApp,
  }) => {
    await frigateApp.installDefaults({
      config: {
        auth: { roles: { night_vahta: VAHTA_CAMERAS } },
      },
      profile: adminProfile({
        role: "night_vahta",
        allowed_cameras: VAHTA_CAMERAS,
      }),
    });
    await frigateApp.goto("/");
    const live = new LivePage(frigateApp.page, true);

    await live.cameraCard("front_door").first().click({
      button: "right",
      timeout: 10_000,
    });

    await expect(
      frigateApp.page.locator('[role="menu"], [data-radix-menu-content]'),
    ).toHaveCount(0);
    await expect(frigateApp.page).not.toHaveURL(/#front_door/);
  });

  test("context menu closes on Escape and leaves body interactive", async ({
    frigateApp,
  }) => {
    await frigateApp.goto("/");
    const live = new LivePage(frigateApp.page, true);
    const menu = await live.openContextMenuOn("front_door");
    await expect(menu).toBeVisible({ timeout: 5_000 });
    await frigateApp.page.keyboard.press("Escape");
    await expect(menu).not.toBeVisible();
    await waitForBodyInteractive(frigateApp.page);
    await expectBodyInteractive(frigateApp.page);
  });
});

test.describe("Live PTZ preset dropdown @critical", () => {
  // Migrated from ptz-overlay.spec.ts. Guards:
  //  1. After selecting a preset, the "Presets" tooltip must not re-pop.
  //  2. Keyboard shortcuts after close should not re-open the dropdown.

  test("selecting a preset closes menu cleanly and does not re-open on keyboard", async ({
    frigateApp,
  }) => {
    test.skip(frigateApp.isMobile, "PTZ preset dropdown is desktop-only");

    await frigateApp.api.install({
      config: {
        cameras: {
          [PTZ_CAMERA]: { onvif: { host: "10.0.0.50" } },
        },
      },
    });
    await frigateApp.page.route(`**/api/${PTZ_CAMERA}/ptz/info`, (route) =>
      route.fulfill({
        json: {
          name: PTZ_CAMERA,
          features: ["pt", "zoom"],
          presets: PRESET_NAMES,
          profiles: [],
        },
      }),
    );

    await installWsFrameCapture(frigateApp.page);
    await frigateApp.goto(`/#${PTZ_CAMERA}`);

    const presetTrigger = frigateApp.page.getByRole("button", {
      name: /presets/i,
    });
    await expect(presetTrigger.first()).toBeVisible({ timeout: 5_000 });
    await presetTrigger.first().click();

    const menu = frigateApp.page
      .locator('[role="menu"], [data-radix-menu-content]')
      .first();
    await expect(menu).toBeVisible({ timeout: 3_000 });

    await menu.getByRole("menuitem", { name: PRESET_NAMES[0] }).first().click();
    await expect(menu).not.toBeVisible({ timeout: 3_000 });

    await waitForWsFrame(
      frigateApp.page,
      (frame) =>
        frame.includes(`"${PTZ_CAMERA}/ptz"`) &&
        frame.includes(`preset_${PRESET_NAMES[0]}`),
    );

    await waitForBodyInteractive(frigateApp.page);
    await expectBodyInteractive(frigateApp.page);

    await expect
      .poll(
        async () =>
          frigateApp.page
            .locator('[role="tooltip"]')
            .filter({ hasText: /presets/i })
            .isVisible()
            .catch(() => false),
        { timeout: 1_000 },
      )
      .toBe(false);

    await frigateApp.page.keyboard.press("ArrowUp");
    await frigateApp.page.keyboard.press("Space");
    await frigateApp.page.keyboard.press("Enter");
    await expect
      .poll(() => menu.isVisible().catch(() => false), { timeout: 1_000 })
      .toBe(false);
  });
});

test.describe("Live mobile layout @critical @mobile", () => {
  test("mobile dashboard has no sidebar and renders cameras", async ({
    frigateApp,
  }) => {
    test.skip(!frigateApp.isMobile, "Mobile-only");
    await frigateApp.goto("/");
    await expect(frigateApp.page.locator("aside")).toHaveCount(0);
    const live = new LivePage(frigateApp.page, false);
    await expect(live.cameraCard("front_door")).toBeVisible({
      timeout: 10_000,
    });
  });

  test("mobile camera tap opens single view", async ({ frigateApp }) => {
    test.skip(!frigateApp.isMobile, "Mobile-only");
    await frigateApp.goto("/");
    const live = new LivePage(frigateApp.page, false);
    await live.cameraCard("front_door").first().click({ timeout: 10_000 });
    await expect(frigateApp.page).toHaveURL(/#front_door/);
  });

  test("mobile onvif single-camera view loads without freezing body", async ({
    frigateApp,
  }) => {
    test.skip(!frigateApp.isMobile, "Mobile-only");
    // Migrated from ptz-overlay.spec.ts — dismissable-layer dedupe smoke test.
    await frigateApp.api.install({
      config: {
        cameras: { [PTZ_CAMERA]: { onvif: { host: "10.0.0.50" } } },
      },
    });
    await frigateApp.page.route(`**/api/${PTZ_CAMERA}/ptz/info`, (route) =>
      route.fulfill({
        json: {
          name: PTZ_CAMERA,
          features: ["pt", "zoom"],
          presets: PRESET_NAMES,
          profiles: [],
        },
      }),
    );
    await frigateApp.goto(`/#${PTZ_CAMERA}`);
    await expectBodyInteractive(frigateApp.page);
    await expect(frigateApp.page.locator("body")).toBeVisible();
  });
});
