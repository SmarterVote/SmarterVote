import { describe, expect, it } from "vitest";
import type { Race } from "$lib/types";
import {
  documentResearch,
  federalView,
  officialJsonLd,
  officialMetaDescription,
  officialPageTitle,
  officialResearchPayload,
  researchIsAbout,
  stateOfficialView,
} from "./profile";
import { makeOfficial } from "./__fixtures__/officials";
import {
  makeLocal,
  makeResearchDocument,
  STATE_FIXTURE,
} from "./__fixtures__/state";

const race = {
  id: "ga-house-05-2026",
  office: "U.S. House of Representatives",
  state: "Georgia",
  election_date: "2026-11-03",
  updated_utc: "2026-10-11T04:04:27Z",
  candidates: [
    { name: "Dana Example", party: "Democratic", summary: "S", issues: {} },
    { name: "Rita Roe", party: "Republican", summary: "Other", issues: {} },
  ],
} as unknown as Race;

describe("officialResearchPayload", () => {
  it("embeds only the matched candidate", () => {
    const payload = officialResearchPayload(race, "dana-example");
    expect(payload).toMatchObject({
      origin: {
        kind: "race",
        raceId: "ga-house-05-2026",
        year: 2026,
        href: "/races/ga-house-05-2026/dana-example/",
      },
      summary: "S",
    });
    expect(JSON.stringify(payload)).not.toContain("Rita Roe");
  });

  it("is null when the race file does not list the candidate", () => {
    expect(officialResearchPayload(race, "someone-else")).toBeNull();
  });
});

describe("head metadata", () => {
  it("fits the title and drops detail for long names", () => {
    expect(officialPageTitle(federalView(makeOfficial()))).toBe(
      "Dana Example, U.S. Representative (GA-5) | Smarter.Vote",
    );
    const long = makeOfficial({ name: "Alexandria Exampleton Longsurname" });
    expect(officialPageTitle(federalView(long)).length).toBeLessThanOrEqual(60);
  });

  it("dates the description so it stays true", () => {
    expect(
      officialMetaDescription(federalView(makeOfficial()), "2026-12-22"),
    ).toBe(
      "Dana Example: U.S. Representative, Georgia's 5th District, as of December 22, 2026. Term dates, contact details, positions and sources.",
    );
  });

  it("drops the job title once the term is over", () => {
    const person = (today: string) => {
      const graph = officialJsonLd(
        federalView(makeOfficial()),
        "2026-12-22",
        today,
      )["@graph"] as Array<{ mainEntity: Record<string, unknown> }>;
      return graph[0].mainEntity;
    };
    expect(person("2026-12-22")).toMatchObject({
      "@type": "Person",
      jobTitle: "U.S. Representative, Georgia's 5th District",
    });
    expect(person("2027-01-04")).not.toHaveProperty("jobTitle");
  });
});

describe("research documents", () => {
  const official = STATE_FIXTURE.officials.find(
    ({ slug }) => slug === "cody-county-elm-county-ar",
  )!;

  it("belong to one person", () => {
    expect(researchIsAbout(makeResearchDocument(), official)).toBe(true);
    expect(
      researchIsAbout(makeResearchDocument({ name: "Kit Other" }), official),
    ).toBe(false);
    expect(
      researchIsAbout(makeResearchDocument({ slug: "someone-else" }), official),
    ).toBe(false);
  });

  it("list actions newest first", () => {
    const { actions, notApplicable } = documentResearch(makeResearchDocument());
    expect(actions.map(({ title }) => title)).toEqual([
      "Cut a budget",
      "Opened a road",
    ]);
    expect(notApplicable).toEqual(["Foreign Policy", "Immigration"]);
  });
});

describe("stateOfficialView", () => {
  it("names the place and links up to it", () => {
    const place = STATE_FIXTURE.jurisdictions.find(
      ({ slug }) => slug === "elm-springs",
    )!;
    expect(stateOfficialView(makeLocal(), "AR", place, true)).toMatchObject({
      title: "Mayor",
      area: "Elm Springs, Arkansas",
      parents: [
        { name: "Arkansas", href: "/officials/state/ar/" },
        { name: "Elm Springs", href: "/officials/state/ar/elm-springs/" },
      ],
      party: null,
      nonpartisan: false,
    });
  });
});
