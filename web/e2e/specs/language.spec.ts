import { test, expect } from "../fixtures/frigate-test";

test.use({ locale: "fr-CA" });

test.beforeEach(async ({ page }) => {
  await page.route("**/api/auth/first_time_login", (route) =>
    route.fulfill({ json: { admin_first_time_login: false } }),
  );
});

test("uses French on the login page for fr-CA @high @mobile", async ({
  page,
}) => {
  await page.goto("/login.html");

  await expect(page.getByRole("button", { name: "Connexion" })).toBeVisible();
  await expect(page.locator("html")).toHaveAttribute("lang", "fr");
});

test("normalizes a saved regional language to a supported catalog @high @mobile", async ({
  page,
}) => {
  await page.addInitScript(() => {
    localStorage.setItem("frigate-ui-language", "fr-CA");
  });
  await page.goto("/login.html");

  await expect(page.getByRole("button", { name: "Connexion" })).toBeVisible();
  await expect(page.locator("html")).toHaveAttribute("lang", "fr");
});

test("honors a saved language over the browser preference @high @mobile", async ({
  page,
}) => {
  await page.addInitScript(() => {
    localStorage.setItem("frigate-ui-language", "en");
  });
  await page.goto("/login.html");

  await expect(page.getByRole("button", { name: "Login" })).toBeVisible();
  await expect(page.locator("html")).toHaveAttribute("lang", "en");
});
