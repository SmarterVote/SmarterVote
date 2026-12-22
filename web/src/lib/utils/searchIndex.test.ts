import { describe, expect, it } from "vitest";
import type { Official } from "$lib/officials/types";
import type { RaceSummary } from "$lib/types";
import {
  buildSearchIndex,
  officialSearchLabel,
  officialSlug,
  parseSearchQuery,
  prepareSearchIndex,
  searchIndex,
} from "./searchIndex";

function race(
  id: string,
  office: string,
  state: string,
  candidates: Array<[string, string]> = [],
  extra: Partial<RaceSummary> = {},
): RaceSummary {
  return {
    id,
    office,
    state,
    jurisdiction: state,
    election_date: "2026-11-03",
    updated_utc: "2026-09-01T00:00:00Z",
    candidates: candidates.map(([name, party]) => ({
      name,
      party,
      incumbent: false,
    })),
    ...extra,
  };
}

// Catalog order deliberately puts the Senate race after many House seats, as
// the published summaries do.
const catalog: RaceSummary[] = [
  ...Array.from({ length: 12 }, (_, i) =>
    race(
      `tx-house-${String(i + 1).padStart(2, "0")}-2026`,
      "U.S. House",
      "Texas",
    ),
  ),
  race("ne-house-02-2026", "U.S. House", "Nebraska", [
    ["Don Bacon", "Republican"],
  ]),
  race("ne-senate-2026", "U.S. Senate", "Nebraska"),
  race("tx-senate-2026", "U.S. Senate", "Texas", [
    ["James Talarico", "Democratic"],
    ["Ken Paxton", "Republican"],
  ]),
  race("tx-governor-2026", "Governor", "Texas", [
    ["Greg Abbott", "Republican"],
  ]),
  race("ga-senate-2026", "U.S. Senate", "Georgia", [
    ["Jamie Texasson", "Independent"],
  ]),
];
const prepared = prepareSearchIndex(buildSearchIndex(catalog));
const ids = (query: string) =>
  searchIndex(prepared, query).races.map((entry) => entry.i);

describe("parseSearchQuery", () => {
  it("drops election years and reads district codes", () => {
    expect(parseSearchQuery("TX-10 2026")).toMatchObject({
      state: "tx",
      district: 10,
      rest: [],
    });
    expect(parseSearchQuery("tx 10").district).toBe(10);
    expect(parseSearchQuery("tx10").district).toBe(10);
    expect(parseSearchQuery("Nebraska 2").district).toBe(2);
    expect(parseSearchQuery("new hampshire").state).toBe("nh");
    expect(parseSearchQuery("2026").terms).toEqual([]);
  });
});

describe("searchIndex ranking", () => {
  it("puts the exact district first for a district code", () => {
    expect(ids("TX-10")).toEqual(["tx-house-10-2026"]);
    expect(ids("tx 10")).toEqual(["tx-house-10-2026"]);
  });

  it("matches the district for a state name and number, not the year", () => {
    expect(ids("Nebraska 2")).toEqual(["ne-house-02-2026"]);
  });

  it("lists a state's statewide races first for a state name", () => {
    expect(ids("Texas").slice(0, 2).sort()).toEqual([
      "tx-governor-2026",
      "tx-senate-2026",
    ]);
    expect(ids("TX").slice(0, 2)).toContain("tx-senate-2026");
  });

  it("ranks office + state matches", () => {
    expect(ids("texas senate")[0]).toBe("tx-senate-2026");
  });

  it("finds candidates by name prefix, not by their race's state", () => {
    const pax = searchIndex(prepared, "pax");
    expect(pax.candidates.map((c) => c.name)).toEqual(["Ken Paxton"]);
    expect(pax.candidates[0].raceId).toBe("tx-senate-2026");

    const texas = searchIndex(prepared, "Texas");
    // "Texasson" is a name match; Texas candidates are not listed just for
    // running in Texas.
    expect(texas.candidates.map((c) => c.name)).toEqual(["Jamie Texasson"]);
  });

  it("caps each list and counts every matched race", () => {
    const result = searchIndex(prepared, "Texas");
    expect(result.races).toHaveLength(5);
    expect(result.totalRaces).toBe(15);
  });

  it("returns nothing for a year on its own", () => {
    expect(searchIndex(prepared, "2026").races).toEqual([]);
  });
});

describe("buildSearchIndex", () => {
  it("is compact: short keys, no photos or forecasts", () => {
    const [entry] = buildSearchIndex([
      race("tx-senate-2026", "U.S. Senate", "Texas", [["A B", "Democratic"]], {
        forecast: null,
      }),
    ]).races;
    expect(Object.keys(entry).sort()).toEqual(
      ["c", "i", "o", "p", "s", "t", "w"].sort(),
    );
    expect(entry.c).toBe("TX");
    expect(entry.o).toBe("S");
    expect(entry.p).toEqual([["A B", "Democratic"]]);
  });
});

function official(
  name: string,
  office: Official["office"],
  state: string | null,
  district: number | null = null,
  aliases: string[] = [],
): Official {
  return {
    slug: name.toLowerCase().replace(/[^a-z]+/g, "-"),
    name,
    aliases,
    party: "Independent",
    office,
    state,
    district,
    phone: "202-555-0100",
  } as Official;
}

describe("officials in the search index", () => {
  const officials = [
    official("Pat President", "president", null),
    official("Ann First", "us_house", "GA", 1),
    official("Bea Fifth", "us_house", "GA", 5),
    official("Gail Pennsylvania", "us_house", "PA", 5),
    official("Bernard Sanders", "us_senate", "GA", null, ["Bernie Sanders"]),
    official("Gus Governor", "governor", "GA"),
    official("Wyatt Large", "us_house", "WY", 0),
    official("Pilar Rico", "us_house", "PR", 0),
  ];
  const index = buildSearchIndex([], officials);
  const names = (query: string) =>
    searchIndex(prepareSearchIndex(index), query).officials.map((o) => o.n);

  it("stores only what the header shows", () => {
    expect(index.officials![2]).toEqual({
      n: "Bea Fifth",
      o: "H",
      c: "GA-05",
      p: "Independent",
    });
    expect(officialSlug(index.officials![2])).toBe("bea-fifth");
    const [collision] = buildSearchIndex(
      [],
      [{ ...officials[2], slug: "bea-fifth-ga" }],
    ).officials!;
    expect(officialSlug(collision)).toBe("bea-fifth-ga");
    expect(index.officials![4].w).toBe("bernie");
    expect(index.officials!.map(officialSearchLabel)).toEqual([
      "President of the United States",
      "U.S. Representative, Georgia's 1st District",
      "U.S. Representative, Georgia's 5th District",
      "U.S. Representative, Pennsylvania's 5th District",
      "U.S. Senator, Georgia",
      "Governor of Georgia",
      "U.S. Representative, Wyoming's At-Large District",
      "Resident Commissioner, Puerto Rico",
    ]);
  });

  it("finds the seat holder for a district, and nobody named like the state", () => {
    expect(names("GA-5")).toEqual(["Bea Fifth"]);
    expect(names("georgia 5th")).toEqual(["Bea Fifth"]);
    expect(names("WY-AL")).toEqual(["Wyatt Large"]);
  });

  it("lists a state's statewide officials before its representatives", () => {
    expect(names("Georgia")).toEqual([
      "Bernard Sanders",
      "Gus Governor",
      "Ann First",
      "Bea Fifth",
    ]);
    expect(names("georgia senator")).toEqual(["Bernard Sanders"]);
    expect(names("Puerto Rico")).toContain("Pilar Rico");
  });

  it("matches names, aliases and national offices", () => {
    expect(names("bernie")).toEqual(["Bernard Sanders"]);
    expect(names("president")).toEqual(["Pat President"]);
  });

  it("works with an index that has no officials", () => {
    const older = prepareSearchIndex(buildSearchIndex(catalog));
    expect(buildSearchIndex(catalog)).not.toHaveProperty("officials");
    expect(searchIndex(older, "Texas").officials).toEqual([]);
    expect(searchIndex(older, "Texas").races).toHaveLength(5);
  });
});
