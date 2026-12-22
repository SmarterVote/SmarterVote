import { test, expect } from "./support/test";
import { gotoAndSettle } from "./support/interactions";

/**
 * Runs against the committed officials file, which changes as people take and
 * leave office, so no spec here names a person: each reads one off the page.
 */
test.describe("officials directory", () => {
  test("lists officials by office and links to their profiles", async ({
    page,
  }) => {
    await gotoAndSettle(page, "/officials/");

    await expect(
      page.getByRole("heading", { level: 1, name: "Elected officials." }),
    ).toBeVisible();
    for (const name of [/^U\.S\. Senate/, /^U\.S\. House/, /^Governors/])
      await expect(page.getByRole("heading", { level: 2, name })).toBeVisible();

    // Every link is in the page without interaction, House members included.
    expect(
      await page.locator('a[href^="/officials/"]').count(),
    ).toBeGreaterThan(500);
  });

  test("opens a state's House members from the keyboard", async ({ page }) => {
    await gotoAndSettle(page, "/officials/");

    const texas = page.locator("#house details").filter({
      has: page.getByRole("heading", { level: 3, name: "Texas", exact: true }),
    });
    const member = texas.getByRole("link").first();
    await expect(member).toBeHidden();
    await texas.locator("summary").focus();
    await page.keyboard.press("Enter");
    await expect(member).toBeVisible();
  });

  test("filters by office and state, and the filters are shareable", async ({
    page,
  }) => {
    await gotoAndSettle(page, "/officials/");

    await page.getByRole("button", { name: "Senate", exact: true }).click();
    await page.getByLabel("State").selectOption({ label: "Georgia" });
    await expect(page).toHaveURL(/office=senate/);
    await expect(page).toHaveURL(/state=Georgia/);

    const cards = page.locator('main a[href^="/officials/"]');
    const count = await cards.count();
    expect(count).toBeGreaterThan(0);
    expect(count).toBeLessThanOrEqual(2);
    await expect(cards.first()).toContainText("U.S. Senator, Georgia");

    // A postal code from a hand-written link works too.
    await gotoAndSettle(page, "/officials/?office=senate&state=GA");
    await expect(cards).toHaveCount(count);
    await expect(
      page.getByRole("button", { name: "Senate", exact: true }),
    ).toHaveAttribute("aria-pressed", "true");
  });

  test("explains a search with no results and can clear it", async ({
    page,
  }) => {
    await gotoAndSettle(page, "/officials/");

    await page.getByLabel("Name").fill("zzzz nobody");
    await expect(page.getByText("No officials found")).toBeVisible();
    await page.getByRole("button", { name: "Clear all filters" }).click();
    await expect(
      page.getByRole("heading", { level: 2, name: /^U\.S\. Senate/ }),
    ).toBeVisible();
    await expect(page.getByLabel("Name")).toHaveValue("");
  });

  test("works without JavaScript", async ({ browser, baseURL }) => {
    const context = await browser.newContext({
      javaScriptEnabled: false,
      baseURL,
    });
    const page = await context.newPage();
    await page.goto("/officials/");
    const senator = page.locator("#senate a").first();
    const name = (
      await senator.locator("span span").first().innerText()
    ).trim();
    await page.goto((await senator.getAttribute("href")) ?? "");
    await expect(page.getByRole("heading", { level: 1, name })).toBeVisible();
    await context.close();
  });
});

test.describe("official profile", () => {
  test("shows the office, term, positions note and sources", async ({
    page,
  }) => {
    await gotoAndSettle(page, "/officials/?office=governor");
    const card = page.locator("#governor a").first();
    const href = (await card.getAttribute("href")) ?? "";
    await card.click();
    await expect(page).toHaveURL(new RegExp(`${href}$`));

    for (const name of ["Office and term", "Links and sources"])
      await expect(page.getByRole("heading", { level: 2, name })).toBeVisible();
    await expect(page.locator("#research")).toBeVisible();
    await expect(page.getByText(/Governor of /).first()).toBeVisible();
    await expect(
      page.locator("#sources").getByRole("link", {
        name: "Report a correction",
      }),
    ).toHaveAttribute("href", "/corrections/");
    await expect(page.locator('link[rel="canonical"]')).toHaveAttribute(
      "href",
      `https://smarter.vote${href}`,
    );
  });

  test("says when the listed term is over", async ({ page }) => {
    // Every listed term will be over by then.
    await page.clock.setFixedTime(new Date("2040-01-05T17:00:00Z"));
    await gotoAndSettle(page, "/officials/?office=senate");
    await expect(page.getByTestId("terms-ended")).toBeVisible();

    await page.locator("#senate a").first().click();
    await expect(page.getByTestId("term-ended")).toContainText(
      /Term ended .+; this page may be out\s+of\s+date/,
    );
    await expect(page.getByText("Current term")).toHaveCount(0);
  });

  test("returns the standard 404 for an unknown slug", async ({ page }) => {
    const response = await page.goto("/officials/nobody-at-all/");
    expect(response?.status()).toBe(404);
    await expect(
      page.getByRole("heading", { name: "Page not found" }),
    ).toBeVisible();
  });
});
