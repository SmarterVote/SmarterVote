import { describe, expect, it } from "vitest";
import {
  explainOfficialMatch,
  matchCandidateToOfficial,
  matchOfficialResearch,
  parseName,
  raceSeat,
} from "./research";
import { makeOfficial, makeSummary } from "./__fixtures__/officials";

const rule = (...args: Parameters<typeof explainOfficialMatch>) =>
  explainOfficialMatch(...args)?.rule ?? null;

const smith = makeOfficial({
  slug: "john-smith",
  name: "John Smith",
  first_name: "John",
  last_name: "Smith",
});

describe("parseName", () => {
  it("folds accents and separates suffixes and nicknames", () => {
    expect(parseName('Robert C. "Bobby" Scott')).toEqual({
      tokens: ["robert", "c", "scott"],
      suffix: null,
      nicknames: ["bobby"],
    });
    expect(parseName("Donald S. Beyer, Jr.")).toMatchObject({
      tokens: ["donald", "s", "beyer"],
      suffix: "jr",
    });
    expect(parseName("Micheál O'Leary").tokens).toEqual(["micheal", "oleary"]);
  });
});

describe("raceSeat", () => {
  it.each([
    ["ga-house-05-2026", "Georgia", "us_house", 5],
    ["az-01-house-2026", "Arizona", "us_house", 1],
    ["ak-house-2026", "Alaska", "us_house", 0],
    ["oh-senate-2026-special", "Ohio", "us_senate", null],
    ["tx-governor-2026", "Texas", "governor", null],
  ])("reads %s", (id, state, office, district) => {
    expect(raceSeat(makeSummary(id, state))).toEqual({
      office,
      state,
      district,
    });
  });

  it("reads a postal code in the state field", () => {
    expect(raceSeat(makeSummary("ca-house-13-2026", "CA"))?.state).toBe(
      "California",
    );
  });

  it("ignores contests for offices we have no officials for", () => {
    expect(raceSeat(makeSummary("ga-mayor-2026", "Georgia"))).toBeNull();
  });
});

describe("seat rule", () => {
  it("matches the flagged incumbent in the official's own seat", () => {
    const race = makeSummary("ga-house-05-2026", "Georgia", [
      "John Smith",
      "Democratic",
      true,
    ]);
    expect(matchOfficialResearch(smith, [race])).toEqual({
      raceId: "ga-house-05-2026",
      candidateSlug: "john-smith",
    });
  });

  it.each([
    [
      "accents",
      { name: "Linda Sánchez", first_name: "Linda", last_name: "Sánchez" },
      "Linda T. Sanchez",
    ],
    [
      "a missing suffix",
      {
        name: "Donald S. Beyer Jr.",
        first_name: "Donald",
        last_name: "Beyer",
      },
      "Don Beyer",
    ],
    [
      "a quoted nickname",
      { name: "Bobby Scott", first_name: "Bobby", last_name: "Scott" },
      'Robert C. "Bobby" Scott',
    ],
    [
      "an alias with an unrelated short form",
      {
        name: "Rafael Edward Cruz",
        first_name: "Rafael",
        last_name: "Cruz",
        aliases: ["Ted Cruz"],
      },
      "Ted Cruz",
    ],
    [
      "a leading initial",
      {
        name: "J. French Hill",
        first_name: "J.",
        last_name: "Hill",
        aliases: ["French Hill"],
      },
      "French Hill",
    ],
    [
      "a two-word surname",
      {
        name: "Monica De La Cruz",
        first_name: "Monica",
        last_name: "De La Cruz",
      },
      "Monica De La Cruz",
    ],
  ])("allows %s", (_label, names, candidate) => {
    const race = makeSummary("ga-house-05-2026", "Georgia", [
      candidate,
      "Democratic",
      true,
    ]);
    expect(rule(makeOfficial(names), [race])).toBe("seat");
  });

  it("allows the name the official goes by when the surname on file is longer", () => {
    const race = makeSummary("ga-house-05-2026", "Georgia", [
      "Darline Graham",
      "Democratic",
      true,
    ]);
    expect(
      rule(
        makeOfficial({
          name: "Darline Graham",
          first_name: "Darline",
          last_name: "Graham Nordone",
        }),
        [race],
      ),
    ).toBe("seat");
  });

  it("does not match a different person with the same surname in the seat", () => {
    // A relative who holds, or once held, the same seat.
    const race = makeSummary("ga-house-05-2026", "Georgia", [
      "Mary Smith",
      "Democratic",
      true,
    ]);
    expect(matchOfficialResearch(smith, [race])).toBeNull();
  });

  it("does not match part of a longer surname", () => {
    const race = makeSummary("ga-house-05-2026", "Georgia", [
      "John Smith Jones",
      "Democratic",
      true,
    ]);
    expect(matchOfficialResearch(smith, [race])).toBeNull();
  });

  it("does not match a contradicting suffix", () => {
    const senior = makeOfficial({
      ...smith,
      name: "John Smith Sr.",
      terms: undefined,
    });
    const race = makeSummary("ga-house-05-2026", "Georgia", [
      "John Smith Jr.",
      "Democratic",
      true,
    ]);
    expect(matchOfficialResearch(senior, [race])).toBeNull();
  });
});

describe("name rule", () => {
  const senate = (name: string, party = "Democratic", incumbent = false) =>
    makeSummary("ga-senate-2026", "Georgia", [name, party, incumbent]);

  it("matches a full name and party in another contest in the state", () => {
    expect(rule(smith, [senate("John Smith")])).toBe("name");
  });

  it("matches in a redrawn district", () => {
    const race = makeSummary("ga-house-09-2026", "Georgia", [
      "John A. Smith",
      "Democratic",
      true,
    ]);
    expect(rule(smith, [race])).toBe("name");
  });

  it("never crosses state lines", () => {
    const race = makeSummary("al-house-05-2026", "Alabama", [
      "John Smith",
      "Democratic",
      true,
    ]);
    expect(matchOfficialResearch(smith, [race])).toBeNull();
  });

  it("needs the same party", () => {
    expect(
      matchOfficialResearch(smith, [senate("John Smith", "Republican")]),
    ).toBeNull();
    expect(matchOfficialResearch(smith, [senate("John Smith", "")])).toBeNull();
  });

  it("does not guess at short forms", () => {
    expect(matchOfficialResearch(smith, [senate("Jack Smith")])).toBeNull();
  });

  it("does not match a same-surname candidate", () => {
    expect(matchOfficialResearch(smith, [senate("Mary Smith")])).toBeNull();
  });

  it.each([
    ["a Jr. running while the parent serves", "John Smith", "John Smith Jr."],
    ["a parent running while the Jr. serves", "John Smith Jr.", "John Smith"],
    ["II against III", "John Smith II", "John Smith III"],
  ])("does not match %s", (_label, name, candidate) => {
    expect(
      matchOfficialResearch(makeOfficial({ ...smith, name }), [
        senate(candidate),
      ]),
    ).toBeNull();
  });

  it("does not match contradicting middle names", () => {
    const official = makeOfficial({ ...smith, name: "John A. Smith" });
    expect(
      matchOfficialResearch(official, [senate("John B. Smith")]),
    ).toBeNull();
    expect(rule(official, [senate("John Adam Smith")])).toBe("name");
  });

  it("refuses when two candidates in the state fit", () => {
    const other = makeSummary("ga-house-02-2026", "Georgia", [
      "John Smith",
      "Democratic",
    ]);
    expect(
      matchOfficialResearch(smith, [senate("John Smith"), other]),
    ).toBeNull();
  });

  it("refuses the exact name when a namesake uses another form of it", () => {
    // Alaska's 2026 Senate race had the senator as "Daniel S. Sullivan" and a
    // challenger, also a Republican, named "Dan J. Sullivan".
    const sullivan = makeOfficial({
      slug: "dan-sullivan",
      name: "Dan Sullivan",
      first_name: "Dan",
      last_name: "Sullivan",
      party: "Republican",
      office: "us_senate",
      state: "AK",
      district: null,
    });
    const race = (flagged: boolean) =>
      makeSummary(
        "ak-senate-2026",
        "Alaska",
        ["Daniel S. Sullivan", "Republican", flagged],
        ["Dan J. Sullivan", "Republican"],
      );
    expect(matchOfficialResearch(sullivan, [race(false)])).toBeNull();
    expect(matchOfficialResearch(sullivan, [race(true)])).toMatchObject({
      candidateSlug: "daniel-s-sullivan",
    });
    const [, challenger] = race(true).candidates;
    expect(
      matchCandidateToOfficial(race(true), challenger, [sullivan]),
    ).toBeNull();
  });

  it("refuses when two officials fit the same candidate", () => {
    const namesake = makeOfficial({
      ...smith,
      slug: "john-smith-ga",
      district: 9,
    });
    expect(
      matchOfficialResearch(smith, [senate("John Smith")], [smith, namesake]),
    ).toBeNull();
  });

  it("refuses a candidate flagged as holding an office the official does not", () => {
    expect(
      matchOfficialResearch(smith, [senate("John Smith", "Democratic", true)]),
    ).toBeNull();
  });

  it("prefers the seat match over a namesake elsewhere in the state", () => {
    const own = makeSummary("ga-house-05-2026", "Georgia", [
      "John Smith",
      "Democratic",
      true,
    ]);
    expect(
      matchOfficialResearch(smith, [senate("John Smith"), own]),
    ).toMatchObject({ raceId: "ga-house-05-2026" });
  });
});

describe("matchOfficialResearch", () => {
  it("never matches the President or Vice President", () => {
    const president = makeOfficial({
      ...smith,
      office: "president",
      state: null,
      district: null,
    });
    const race = makeSummary("ga-senate-2026", "Georgia", [
      "John Smith",
      "Democratic",
    ]);
    expect(matchOfficialResearch(president, [race])).toBeNull();
  });

  it("refuses two people in one race who share a page address", () => {
    const race = makeSummary(
      "ga-house-05-2026",
      "Georgia",
      ["John Smith", "Democratic", true],
      ["John Smith", "Republican"],
    );
    expect(matchOfficialResearch(smith, [race])).toBeNull();
  });
});

describe("matchCandidateToOfficial", () => {
  const officials = [smith, makeOfficial()];

  it("finds the incumbent from the race alone", () => {
    const race = makeSummary(
      "ga-house-05-2026",
      "Georgia",
      ["John Smith", "Democratic", true],
      ["Rita Roe", "Republican"],
    );
    expect(matchCandidateToOfficial(race, race.candidates[0], officials)).toBe(
      "john-smith",
    );
    expect(
      matchCandidateToOfficial(race, race.candidates[1], officials),
    ).toBeNull();
  });

  it("uses the name rule only when it can check the whole state", () => {
    const race = makeSummary("ga-senate-2026", "Georgia", [
      "John Smith",
      "Democratic",
    ]);
    const [candidate] = race.candidates;
    expect(matchCandidateToOfficial(race, candidate, officials)).toBeNull();
    expect(matchCandidateToOfficial(race, candidate, officials, [race])).toBe(
      "john-smith",
    );
    const namesake = makeSummary("ga-house-02-2026", "Georgia", [
      "John Smith",
      "Democratic",
    ]);
    expect(
      matchCandidateToOfficial(race, candidate, officials, [race, namesake]),
    ).toBeNull();
  });
});
