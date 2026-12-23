import { describe, expect, it } from "vitest";
import officialsFile from "./officials.json";
import { OFFICIALS_FIXTURE } from "./__fixtures__/officials";
import { STATE_FIXTURE } from "./__fixtures__/state";
import { federalElection, stateElection } from "./election-rules.server";
import {
  generalElectionDay,
  nextElectionText,
  nextElectionYear,
} from "./elections";
import type { StateOfficeKind, StateOfficial } from "./state-types";
import type { Official } from "./types";

const TODAY = "2026-12-23";
const people = (officialsFile as unknown as { officials: Official[] })
  .officials;
const federal = (office: Official["office"], state: string | null) =>
  people.find((p) => p.office === office && p.state === state)!;
const next = (official: Official, today = "2027-06-01") =>
  nextElectionText(federalElection(official), official, today);
const local = (office: StateOfficeKind, more: Partial<StateOfficial> = {}) =>
  ({
    ...STATE_FIXTURE.officials[0],
    term_end: null,
    office,
    ...more,
  }) as StateOfficial;
const rule = (
  official: StateOfficial,
  id = "ar/fayetteville",
  population = 94_311,
) => stateElection(official, "AR", { id, population })!;

describe("the election calendar", () => {
  it("finds the Tuesday after the first Monday", () => {
    expect(generalElectionDay(2022)).toBe("2022-11-08");
    expect(generalElectionDay(2026)).toBe("2026-11-03");
    expect(generalElectionDay(2028)).toBe("2028-11-07");
  });

  it("moves to the next cycle the day after the election", () => {
    const cycle = { year: 2026, every: 4 };
    expect(nextElectionYear(cycle, "2026-11-03")).toBe(2026);
    expect(nextElectionYear(cycle, "2026-11-04")).toBe(2030);
    expect(nextElectionYear({ year: 2028, every: 4 }, "2023-01-01")).toBe(2024);
  });
});

describe("federal offices", () => {
  it("dates each seat from its own term", () => {
    expect(next(federal("president", null))).toBe("November 2028");
    for (const senator of people.filter((p) => p.office === "us_senate"))
      expect(next(senator)).toBe(
        `November ${{ 2027: 2032, 2029: 2028, 2031: 2030 }[Number(senator.term_end!.slice(0, 4))]}`,
      );
    expect(next(federal("us_house", "PR"))).toBe("November 2028");
  });

  it("covers every governor", () => {
    const governors = people.filter((p) => p.office === "governor");
    expect(governors).toHaveLength(55);
    for (const governor of governors)
      expect(federalElection(governor).limit, governor.state!).toBeTruthy();
    expect(next(federal("governor", "LA"))).toBe("2027");
    expect(next(federal("governor", "VT"))).toBe("November 2028");
    expect(next(federal("governor", "VA"))).toBe("November 2029");
    expect(next(federal("governor", "AR"))).toBe("November 2030");
  });

  it("says when voters have already filled the next term", () => {
    const { election, term } = {
      election: federalElection(OFFICIALS_FIXTURE.officials[0]),
      term: { term_start: "2025-01-03", term_end: "2027-01-03" },
    };
    const cycle = { ...election, cycle: { year: 2026, every: 2 } };
    expect(nextElectionText(cycle, term, TODAY)).toBe(
      "November 2028. Voters filled the next term in November 2026.",
    );
    const sworn = { term_start: "2026-12-07", term_end: null };
    expect(nextElectionText(cycle, sworn, TODAY)).toBe("November 2028");
    expect(nextElectionText(cycle, term, "2027-01-04")).toBe("November 2028");
  });
});

describe("Arkansas offices", () => {
  const text = (election: ReturnType<typeof rule>) =>
    nextElectionText(
      election,
      { term_start: null, term_end: null },
      "2027-06-01",
    );

  it("uses the cycle the results show for a city", () => {
    expect(text(rule(local("mayor")))).toBe("November 2028");
    expect(text(rule(local("mayor"), "ar/little-rock", 202_591))).toBe(
      "November 2030",
    );
    expect(text(rule(local("mayor"), "ar/nowhere", 90))).toMatch(
      /^Date not confirmed/,
    );
  });

  it("reads council seats from the term the city lists", () => {
    const seat = (term_end: string | null) =>
      text(rule(local("city_council", { term_end })));
    expect(seat("2026-12-31")).toBe("November 2030");
    expect(seat("2028-12-31")).toBe("November 2028");
    expect(seat(null)).toMatch(/^Date not confirmed/);
  });

  it("splits the state senate by the 2024 ballot", () => {
    const seat = (district: number) =>
      text(rule(local("state_senate", { seat: `District ${district}` })));
    expect(seat(29)).toBe("November 2028");
    expect(seat(30)).toBe("November 2030");
  });

  it("does not guess a judge's election year", () => {
    expect(text(rule(local("supreme_court")))).toBe(
      "Date not confirmed; terms are eight years",
    );
  });

  it("admits an office it has not settled", () => {
    const clerk = rule(local("city_clerk"), "ar/nowhere", 90);
    expect(clerk.limit).toBe("Not confirmed yet");
    expect(text(clerk)).toBe("Date not confirmed");
  });

  it("has no rules for other states yet", () => {
    expect(stateElection(local("mayor"), "TX", undefined)).toBeNull();
  });
});
