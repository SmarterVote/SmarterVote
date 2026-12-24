import { describe, expect, it } from "vitest";
import {
  OFFICIAL_STATE_CODES,
  officialPages,
} from "../../../scripts/generate-sitemap.mjs";
import { STATE_FIXTURE } from "$lib/officials/__fixtures__/state";
import { indexStateFile } from "$lib/officials/data.server";
import { allStateNames } from "$lib/officials/labels";
import { hasOwnPage } from "$lib/officials/pages";
import {
  officialPath,
  OFFICIALS_PATH,
  placePath,
  statePath,
} from "$lib/officials/paths";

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
    const pages = officialPages(file, { sourceDate: "2027-01-05" });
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

  it("has the same states as the site", () => {
    expect([...OFFICIAL_STATE_CODES].sort()).toEqual(
      allStateNames()
        .map(({ code }) => code.toLowerCase())
        .sort(),
    );
  });

  it("lists places with officials, but local people only once researched", () => {
    const paths = officialPages(file, {
      stateCodes: ["ar", "ga"],
      stateFiles: [STATE_FIXTURE],
      researched: new Set(["cody-county-elm-county-ar"]),
    }).map((page) => page.path);
    const state = indexStateFile(STATE_FIXTURE);
    expect(paths).toEqual([
      OFFICIALS_PATH,
      statePath("ar"),
      statePath("ga"),
      officialPath("jane-doe"),
      officialPath("sam-poe-ga"),
      ...STATE_FIXTURE.jurisdictions
        .filter((place) => hasOwnPage(place, state))
        .map((place) => placePath("ar", place.slug)),
      officialPath("cody-county-elm-county-ar"),
    ]);
    expect(paths).not.toContain(placePath("ar", "quiet-corner"));
  });
});
