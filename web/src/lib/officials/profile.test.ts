import { describe, expect, it } from "vitest";
import type { Race } from "$lib/types";
import {
  officialJsonLd,
  officialMetaDescription,
  officialPageTitle,
  officialResearchPayload,
} from "./profile";
import { makeOfficial } from "./__fixtures__/officials";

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
      raceId: "ga-house-05-2026",
      year: 2026,
      href: "/races/ga-house-05-2026/dana-example/",
      candidate: { name: "Dana Example", summary: "S" },
    });
    expect(JSON.stringify(payload)).not.toContain("Rita Roe");
  });

  it("is null when the race file does not list the candidate", () => {
    expect(officialResearchPayload(race, "someone-else")).toBeNull();
  });
});

describe("head metadata", () => {
  it("fits the title and drops detail for long names", () => {
    expect(officialPageTitle(makeOfficial())).toBe(
      "Dana Example, U.S. Representative (GA-5) | Smarter.Vote",
    );
    const long = makeOfficial({ name: "Alexandria Exampleton Longsurname" });
    expect(officialPageTitle(long).length).toBeLessThanOrEqual(60);
  });

  it("dates the description so it stays true", () => {
    expect(officialMetaDescription(makeOfficial(), "2026-12-22")).toBe(
      "Dana Example: U.S. Representative, Georgia's 5th District, as of December 22, 2026. Term dates, contact details, service history and sources.",
    );
  });

  it("drops the job title once the term is over", () => {
    const person = (today: string) => {
      const graph = officialJsonLd(makeOfficial(), "2026-12-22", today)[
        "@graph"
      ] as Array<{ mainEntity: Record<string, unknown> }>;
      return graph[0].mainEntity;
    };
    expect(person("2026-12-22")).toMatchObject({
      "@type": "Person",
      jobTitle: "U.S. Representative, Georgia's 5th District",
    });
    expect(person("2027-01-04")).not.toHaveProperty("jobTitle");
  });
});
