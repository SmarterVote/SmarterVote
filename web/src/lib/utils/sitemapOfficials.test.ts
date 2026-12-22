import { describe, expect, it } from "vitest";
import { officialPages } from "../../../scripts/generate-sitemap.mjs";
import { officialPath, OFFICIALS_PATH } from "$lib/officials/paths";

describe("official pages in the sitemap", () => {
  const file = {
    as_of: "2026-12-20",
    officials: [{ slug: "jane-doe" }, { slug: "sam-poe-ga" }],
  };

  it("lists the directory and each profile at the site's own URLs", () => {
    expect(officialPages(file).map((page) => page.path)).toEqual([
      OFFICIALS_PATH,
      officialPath("jane-doe"),
      officialPath("sam-poe-ga"),
    ]);
  });

  it("dates profiles by the data, not by the build or the page source", () => {
    const pages = officialPages(file, "2027-01-05");
    expect(pages.map((page) => page.lastmod)).toEqual([
      "2027-01-05",
      "2026-12-20",
      "2026-12-20",
    ]);
  });

  it("omits lastmod rather than inventing one", () => {
    expect(
      officialPages({ as_of: "", officials: [{ slug: "a" }] }).map(
        (page) => page.lastmod,
      ),
    ).toEqual([undefined, undefined]);
    expect(officialPages({ as_of: "2026-12-20", officials: [] })).toHaveLength(
      1,
    );
  });
});
