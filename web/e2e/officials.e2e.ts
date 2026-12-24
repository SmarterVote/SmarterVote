import { test, expect } from "./support/test";
import { gotoAndSettle } from "./support/interactions";
import { mockCensusGeocoder } from "./support/network";
import {
  FAYETTEVILLE_CENSUS_RESPONSE,
  OHIO_DISTRICT_05_CENSUS_RESPONSE,
} from "./fixtures/census";

/**
 * Runs against the committed officials files, which change as people take and
 * leave office, so no spec here names a person: each reads one off the page.
 * State and local data exists only for some states, so none is assumed.
 */
test.describe("officials entry page", () => {
  test("finds a visitor's officials by address without exposing it", async ({
    page,
  }) => {
    await mockCensusGeocoder(page, OHIO_DISTRICT_05_CENSUS_RESPONSE);
    await gotoAndSettle(page, "/officials/");
    await expect(
      page.getByRole("heading", { level: 1, name: "Who represents you?" }),
    ).toBeVisible();

    await page.getByLabel("Home address").fill("1 Example St, Toledo, OH");
    await page.getByRole("button", { name: "Show my officials" }).click();
    await expect(page).toHaveURL(/\/officials\/state\/oh\/\?district=05$/);

    const yours = page.getByTestId("your-officials");
    await expect(yours).toContainText("Ohio, 5th Congressional District");
    await expect(yours).toContainText("President");
    await expect(yours.getByText("U.S. Senator").first()).toBeVisible();
    // The lookup knows nothing smaller than a congressional district.
    await expect(yours).toContainText("can’t say which of them are yours");
    expect(
      await page.evaluate(() => JSON.stringify(sessionStorage)),
    ).not.toMatch(/Example St/);
  });

  test("shows every level down to the city, from a link without the address", async ({
    page,
  }) => {
    await mockCensusGeocoder(page, FAYETTEVILLE_CENSUS_RESPONSE);
    await gotoAndSettle(page, "/officials/");
    await page.getByLabel("Home address").fill("1 Example St, Fayetteville");
    await page.getByRole("button", { name: "Show my officials" }).click();
    await expect(page).toHaveURL(
      /\/state\/ar\/\?district=03&senate=30&house=21&county=washington-county&city=fayetteville&school=/,
    );

    const yours = page.getByTestId("your-officials");
    for (const role of [
      "State Senator, District 30",
      "State Representative, District 21",
      "Sheriff",
      "Mayor",
    ])
      await expect(yours.getByText(role, { exact: true })).toBeVisible();
    await expect(yours).toContainText("can’t tell which ward");
    await page.reload();
    await expect(yours.getByText("Mayor", { exact: true })).toBeVisible();

    await yours
      .getByRole("link", { name: "More about Fayetteville", exact: true })
      .click();
    await expect(page).toHaveURL(/\/state\/ar\/fayetteville\/$/);
  });

  test("searches by name and opens the profile from the keyboard", async ({
    page,
  }) => {
    await gotoAndSettle(page, "/officials/state/ga/");
    const name = (
      await page.locator("#congress .person-name").first().innerText()
    ).trim();

    await gotoAndSettle(page, "/officials/");
    await page.getByLabel("Search by name, office or place").fill(name);
    const hit = page
      .getByTestId("officials-results")
      .getByRole("link", { name })
      .first();
    await expect(hit).toBeVisible();
    await expect(page).toHaveURL(/\?q=/);
    await hit.focus();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("heading", { level: 1, name })).toBeVisible();
  });

  test("says when a search finds nobody", async ({ page }) => {
    await gotoAndSettle(page, "/officials/?q=zzzz+nobody");
    await expect(page.getByText("No officials or places found.")).toBeVisible();
  });

  test("keeps links to the old filtered list useful", async ({ page }) => {
    await page.goto("/officials/?state=GA");
    await expect(page).toHaveURL(/\/officials\/state\/ga\/$/);

    await gotoAndSettle(page, "/officials/?office=senate");
    await expect(page.locator("#senate a").first()).toBeVisible();
  });
});

test.describe("state officials", () => {
  test("shows the delegation and is honest about gaps", async ({ page }) => {
    await gotoAndSettle(page, "/officials/state/tx/");
    await expect(
      page.getByRole("heading", { level: 1, name: "Texas officials" }),
    ).toBeVisible();
    expect(await page.locator("#congress .person").count()).toBeGreaterThan(30);
    await expect(
      page.getByText(/gap in our work|unevenly/).first(),
    ).toBeVisible();
  });

  test("covers every state from the entry page", async ({ page }) => {
    await gotoAndSettle(page, "/officials/");
    await expect(page.locator("#states .state-link")).toHaveCount(56);
    await page.locator("#states").getByRole("link", { name: "Guam" }).click();
    await expect(
      page.getByRole("heading", { level: 1, name: "Guam officials" }),
    ).toBeVisible();
  });
});

test.describe("official profile", () => {
  test("shows the office, contact, positions note and sources", async ({
    page,
  }) => {
    await gotoAndSettle(page, "/officials/state/ga/");
    const link = page.locator("#congress .person-name").first();
    const href = (await link.getAttribute("href")) ?? "";
    await link.click();
    await expect(page).toHaveURL(new RegExp(`${href}$`));

    await expect(page.getByText("Governor", { exact: true })).toBeVisible();
    await expect(
      page.getByRole("navigation", { name: "Breadcrumb" }),
    ).toContainText("Georgia");
    await expect(
      page.getByRole("heading", { level: 2, name: "Positions on key issues" }),
    ).toBeVisible();
    await expect(
      page
        .locator("#sources")
        .getByRole("link", { name: "Report a correction" }),
    ).toHaveAttribute("href", "/corrections/");
    await expect(page.locator('link[rel="canonical"]')).toHaveAttribute(
      "href",
      `https://smarter.vote${href}`,
    );
    await expect(page.locator('meta[name="robots"]')).toHaveCount(0);
  });

  test("says when the listed term is over", async ({ page }) => {
    // Every listed term will be over by then.
    await page.clock.setFixedTime(new Date("2040-01-05T17:00:00Z"));
    await gotoAndSettle(page, "/officials/state/ga/");
    await expect(page.getByTestId("terms-ended").first()).toBeVisible();

    await page
      .locator("#congress .person")
      .filter({ hasText: "U.S. Senator" })
      .first()
      .getByRole("link")
      .first()
      .click();
    await expect(page.getByTestId("term-ended")).toContainText(
      /Term ended .+; this page may be out\s+of\s+date/,
    );
    await expect(page.getByText(/In office since/)).toHaveCount(0);
  });

  test("returns the standard 404 for an unknown page", async ({ page }) => {
    for (const path of ["nobody-at-all", "state/zz", "state/ga/nowhere"]) {
      const response = await page.goto(`/officials/${path}/`);
      expect(response?.status()).toBe(404);
      await expect(
        page.getByRole("heading", { name: "Page not found" }),
      ).toBeVisible();
    }
  });
});

test("officials pages work without JavaScript", async ({
  browser,
  baseURL,
}) => {
  const context = await browser.newContext({
    javaScriptEnabled: false,
    baseURL,
  });
  const page = await context.newPage();
  await page.goto("/officials/");
  await page
    .locator("#states")
    .getByRole("link", { name: "Ohio", exact: true })
    .click();
  const person = page.locator("#congress .person-name").first();
  const name = (await person.innerText()).trim();
  await person.click();
  await expect(page.getByRole("heading", { level: 1, name })).toBeVisible();
  await context.close();
});
