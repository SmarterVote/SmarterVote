import { cleanup, render, screen, waitFor } from "@testing-library/svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import OfficialProfile from "./OfficialProfile.svelte";
import type { OfficialPageData } from "$lib/officials/profile";
import { makeOfficial } from "$lib/officials/__fixtures__/officials";

beforeEach(() => {
  vi.useFakeTimers({
    now: new Date("2026-12-22T17:00:00Z"),
    toFake: ["Date"],
  });
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

function pageData(overrides: Partial<OfficialPageData> = {}): OfficialPageData {
  return {
    official: makeOfficial({
      phone: "202-225-0000",
      website: "https://example.house.gov/",
    }),
    asOf: "2026-12-22",
    today: "2026-12-22",
    research: { status: "none" },
    ...overrides,
  };
}

describe("OfficialProfile", () => {
  it("shows the office, term and contact details", () => {
    render(OfficialProfile, { data: pageData() });
    expect(
      screen.getByRole("heading", { level: 1, name: "Dana Example" }),
    ).toBeTruthy();
    expect(screen.getByText("Current term")).toBeTruthy();
    expect(screen.getByText("January 3, 2025 – January 3, 2027")).toBeTruthy();
    expect(
      screen.getByRole("link", { name: "202-225-0000" }).getAttribute("href"),
    ).toBe("tel:+12022250000");
    expect(screen.queryByTestId("term-ended")).toBeNull();
  });

  it("says a term is over when the build already knew", () => {
    vi.setSystemTime(new Date("2027-01-05T17:00:00Z"));
    render(OfficialProfile, { data: pageData({ today: "2027-01-05" }) });
    expect(
      screen.getByTestId("term-ended").textContent?.replace(/\s+/g, " "),
    ).toContain("Term ended January 3, 2027; this page may be out of date.");
    expect(screen.queryByText("Current term")).toBeNull();
    expect(screen.queryByText("In office since")).toBeNull();
    expect(screen.queryByText(/– present/)).toBeNull();
  });

  it("says a term is over on hydration of a page built before it ended", async () => {
    vi.setSystemTime(new Date("2027-01-05T17:00:00Z"));
    render(OfficialProfile, { data: pageData() });
    await waitFor(() => expect(screen.getByTestId("term-ended")).toBeTruthy());
  });

  it("does not call an old record with no end date current", async () => {
    vi.setSystemTime(new Date("2027-02-01T17:00:00Z"));
    render(OfficialProfile, {
      data: pageData({
        official: makeOfficial({ office: "governor", term_end: null }),
      }),
    });
    await waitFor(() =>
      expect(screen.getByTestId("term-undated")).toBeTruthy(),
    );
    expect(screen.queryByText("Current term")).toBeNull();
    expect(screen.queryByText(/– present/)).toBeNull();
  });

  it("does not trust a reader's clock that is behind the build", async () => {
    vi.setSystemTime(new Date("2020-01-05T17:00:00Z"));
    render(OfficialProfile, { data: pageData({ today: "2027-01-05" }) });
    expect(screen.getByTestId("term-ended")).toBeTruthy();
  });

  it("says plainly that positions have not been researched", () => {
    render(OfficialProfile, { data: pageData() });
    expect(
      screen.getByText(/We have not researched Dana Example's positions yet/),
    ).toBeTruthy();
  });

  it("does not call unreadable research missing", () => {
    render(OfficialProfile, {
      data: pageData({ research: { status: "unavailable", href: null } }),
    });
    expect(screen.queryByText(/have not researched/)).toBeNull();
    expect(screen.getByText(/couldn't load/)).toBeTruthy();
  });

  it("shows matched research with its date, year and candidate page", () => {
    render(OfficialProfile, {
      data: pageData({
        research: {
          status: "found",
          research: {
            raceId: "ga-house-05-2026",
            raceTitle: "2026 Georgia's 5th Congressional District Election",
            year: 2026,
            updatedUtc: "2026-10-11T04:04:27Z",
            href: "/races/ga-house-05-2026/dana-example/",
            candidate: {
              name: "Dana Example",
              summary: "Dana Example is a former teacher.",
              summary_sources: [],
              issues: {
                Healthcare: {
                  stance: "Supports a made-up clinic bill.",
                  confidence: "high",
                  sources: [],
                },
              },
            },
          },
        },
      }),
    });
    expect(
      screen.getByRole("heading", { name: "2026 campaign research" }),
    ).toBeTruthy();
    expect(screen.getByText(/last updated October 11, 2026/)).toBeTruthy();
    expect(
      screen.getAllByText("Supports a made-up clinic bill.").length,
    ).toBeGreaterThan(0);
    expect(
      screen
        .getByRole("link", { name: /full 2026 candidate page/ })
        .getAttribute("href"),
    ).toBe("/races/ga-house-05-2026/dana-example/");
  });
});
