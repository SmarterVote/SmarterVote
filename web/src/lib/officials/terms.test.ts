import { describe, expect, it } from "vitest";
import type { OfficialTerm } from "./types";
import {
  entryNote,
  formatOfficialDate,
  hasTermEnded,
  isUndatedTermStale,
  periodDates,
  servicePeriods,
  todayIso,
  phoneHref,
  termStatus,
} from "./terms";

const term = (
  start: string,
  end: string | null,
  overrides: Partial<OfficialTerm> = {},
): OfficialTerm => ({
  office: "us_house",
  state: "GA",
  district: 5,
  party: "Democratic",
  start,
  end,
  ...overrides,
});

describe("term end", () => {
  it("counts the last day as part of the term", () => {
    expect(hasTermEnded("2027-01-03", "2027-01-02")).toBe(false);
    expect(hasTermEnded("2027-01-03", "2027-01-03")).toBe(false);
    expect(hasTermEnded("2027-01-03", "2027-01-04")).toBe(true);
    expect(hasTermEnded(null, "2099-01-01")).toBe(false);
  });

  it("flags an old record with no end date", () => {
    expect(isUndatedTermStale(null, "2026-12-22", "2027-01-05")).toBe(false);
    expect(isUndatedTermStale(null, "2026-12-22", "2027-01-06")).toBe(true);
    expect(isUndatedTermStale("2029-01-03", "2026-12-22", "2027-06-01")).toBe(
      false,
    );
  });

  it("uses the date in Washington, whatever the server's time zone", () => {
    expect(todayIso(new Date("2027-01-04T04:30:00Z"))).toBe("2027-01-03");
    expect(todayIso(new Date("2027-01-04T05:30:00Z"))).toBe("2027-01-04");
  });

  it("formats a date-only value as the day it names", () => {
    expect(formatOfficialDate("2027-01-03")).toBe("January 3, 2027");
    expect(formatOfficialDate(null)).toBe("");
  });
});

describe("servicePeriods", () => {
  it("merges back-to-back terms in one seat and lists the newest first", () => {
    const periods = servicePeriods([
      term("2017-01-03", "2019-01-03", { district: 4 }),
      term("2019-01-03", "2021-01-03"),
      term("2021-01-05", "2023-01-03"),
      term("2023-01-03", "2025-01-03"),
    ]);
    expect(periods).toEqual([
      { ...term("2019-01-03", "2025-01-03"), terms: 3 },
      { ...term("2017-01-03", "2019-01-03", { district: 4 }), terms: 1 },
    ]);
  });

  it("keeps a gap, a party change and a new office apart", () => {
    expect(
      servicePeriods([
        term("2011-01-03", "2013-01-03"),
        term("2015-01-03", "2017-01-03"),
        term("2017-01-03", "2019-01-03", { party: "Independent" }),
        term("2019-01-03", "2025-01-03", {
          office: "us_senate",
          district: null,
        }),
      ]),
    ).toHaveLength(4);
  });
});

describe("periodDates", () => {
  const period = { start: "2021-01-03", end: "2027-01-03" };

  it("says present only while the term runs", () => {
    expect(periodDates(period, "2026-12-22", true)).toBe(
      "January 3, 2021 – present",
    );
    expect(periodDates(period, "2027-01-04", true)).toBe(
      "January 3, 2021 – January 3, 2027",
    );
    expect(periodDates(period, "2026-12-22")).toBe(
      "January 3, 2021 – January 3, 2027",
    );
  });

  it("does not invent an end date", () => {
    expect(periodDates({ start: "2021-01-03", end: null }, "2026-12-22")).toBe(
      "From January 3, 2021",
    );
  });
});

describe("entryNote", () => {
  it("is silent unless the source says they were not elected", () => {
    expect(entryNote({ elected: true, office: "us_senate" })).toBeNull();
    expect(entryNote({ elected: null, office: "governor" })).toBeNull();
    expect(entryNote({ elected: false, office: "us_senate" })).toMatch(
      /^Appointed/,
    );
    expect(entryNote({ elected: false, office: "governor" })).toMatch(
      /succession or appointment/,
    );
  });
});

describe("phoneHref", () => {
  it("reads common formats and extensions, and nothing else", () => {
    expect(phoneHref("(479) 555-0101")).toBe("tel:+14795550101");
    expect(phoneHref("1-479-555-0101 ext. 14")).toBe("tel:+14795550101,14");
    expect(phoneHref("555-0101")).toBeNull();
    expect(phoneHref(null)).toBeNull();
  });
});

describe("termStatus", () => {
  const dates = {
    in_office_since: "2021-01-03",
    term_start: "2025-01-03",
    term_end: "2027-01-03",
    term_end_basis: "source" as "source" | "law" | null,
  };
  const status = (overrides: Partial<typeof dates> | object, today: string) =>
    termStatus({ ...dates, ...overrides }, "2026-12-22", today);

  it("states only what the sources or the law say", () => {
    expect(status({}, "2026-12-22")).toBe(
      "In office since January 3, 2021. Term ends January 3, 2027.",
    );
    expect(status({ term_end_basis: "law" }, "2026-12-22")).toContain(
      "By law, the term ends January 3, 2027.",
    );
    expect(status({ term_end: null }, "2026-12-22")).toBe(
      "In office since January 3, 2021. Our sources do not say when the term ends.",
    );
    expect(
      status(
        { in_office_since: null, term_start: null, term_end: null },
        "2026-12-22",
      ),
    ).toBe("Our sources do not publish term dates for this office.");
  });

  it("stops calling a record current once it is over or stale", () => {
    expect(status({}, "2027-01-04")).toBe("Listed term ended January 3, 2027.");
    expect(status({ term_end: null }, "2027-02-01")).toMatch(/^Took office/);
  });
});
