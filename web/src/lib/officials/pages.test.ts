import { describe, expect, it } from "vitest";
import { indexStateFile } from "./data.server";
import {
  coverageNotes,
  hasOwnPage,
  houseSeatFor,
  listText,
  localColleagues,
  federalColleagues,
  officialsHome,
  placePage,
  statePage,
} from "./pages";
import type { OfficialsCoverage } from "./state-types";
import { makeOfficial, OFFICIALS_FIXTURE } from "./__fixtures__/officials";
import { STATE_FIXTURE } from "./__fixtures__/state";

const TODAY = "2026-12-22";
const state = indexStateFile(STATE_FIXTURE);
const place = (slug: string) =>
  STATE_FIXTURE.jurisdictions.find((entry) => entry.slug === slug)!;
const local = (slug: string) =>
  STATE_FIXTURE.officials.find((entry) => entry.slug === slug)!;

describe("officialsHome", () => {
  it("lists every state and marks those with local data", () => {
    const home = officialsHome(OFFICIALS_FIXTURE, [state], TODAY);
    expect(home.states).toHaveLength(56);
    expect(home.states.filter((s) => s.local).map((s) => s.code)).toEqual([
      "AR",
    ]);
    expect(home.house).toEqual({ members: 2, vacant: 1 });
    expect(officialsHome(OFFICIALS_FIXTURE, [], TODAY).states).toHaveLength(56);
  });
});

describe("statePage", () => {
  it("works for a state whose local officials we have not collected", () => {
    const page = statePage("tx", OFFICIALS_FIXTURE, null, TODAY);
    expect(page).toMatchObject({
      name: "Texas",
      localAsOf: null,
      sections: [],
      counties: [],
    });
    // Seats in order, the vacant one included.
    expect(page.house.map((seat) => [seat.role, !!seat.person])).toEqual([
      ["7th District", true],
      ["18th District", false],
    ]);
  });

  it("lists only places that have officials, and names the rest", () => {
    const page = statePage("ar", OFFICIALS_FIXTURE, state, TODAY);
    expect(page.counties).toEqual([["elm-county", "Elm County"]]);
    expect(page.cities).toEqual([["elm-springs", "Elm Springs"]]);
    expect(page.uncollected).toEqual(["Quiet Corner"]);
    expect(hasOwnPage(place("quiet-corner"), state)).toBe(false);
  });

  it("orders seats by number and says what is missing", () => {
    const senate = statePage(
      "ar",
      OFFICIALS_FIXTURE,
      state,
      TODAY,
    ).sections.find((section) => section.id === "state-senate")!;
    expect(senate.people.map((person) => person.role)).toEqual([
      "District 2",
      "District 10",
    ]);
    expect(senate.notes).toEqual([
      "1 seat is vacant.",
      "We have found 2 of 35 seats.",
    ]);
  });
});

describe("houseSeatFor", () => {
  const { house } = statePage("tx", OFFICIALS_FIXTURE, null, TODAY);

  it("finds a member, a vacancy or nothing", () => {
    expect(houseSeatFor(house, "07")?.person?.slug).toBe("alex-sample");
    expect(houseSeatFor(house, "18")?.person).toBeNull();
    expect(houseSeatFor(house, "99")).toBeFalsy();
  });

  it("reads 00 and 98 as the only seat of a state or territory", () => {
    const only = statePage(
      "ak",
      {
        ...OFFICIALS_FIXTURE,
        officials: [makeOfficial({ state: "AK", district: 0 })],
      },
      null,
      TODAY,
    ).house;
    expect(houseSeatFor(only, "00")?.person?.slug).toBe("dana-example");
  });
});

describe("coverageNotes", () => {
  const row = (overrides: Partial<OfficialsCoverage>): OfficialsCoverage => ({
    jurisdiction_id: "ar/x",
    office: "trial_court",
    expected: null,
    found: 1,
    vacant: 0,
    status: "partial",
    note: null,
    ...overrides,
  });

  it("says one thing per office, however many districts it has", () => {
    expect(
      coverageNotes([row({}), row({ jurisdiction_id: "ar/y" })], []),
    ).toEqual(["This list may be incomplete."]);
  });

  it("explains a post that is part of another one", () => {
    const note = "Not a separate post here: the sheriff also collects taxes.";
    expect(
      coverageNotes(
        [row({ office: "collector", found: 0, status: "complete", note })],
        [],
      ),
    ).toEqual([note]);
  });

  it("does not call a filled one-person post incomplete", () => {
    expect(coverageNotes([row({ office: "city_attorney" })], [])).toEqual([]);
  });

  it("keeps not collected apart from looked for", () => {
    const notes = (status: OfficialsCoverage["status"]) =>
      coverageNotes([row({ found: 0, status })], []);
    expect(notes("not_started")).toEqual(["We have not collected these yet."]);
    expect(notes("not_found")).toEqual([
      "We looked and found no reliable source.",
    ]);
  });
});

describe("placePage", () => {
  it("shows a county's own officials, courts and places", () => {
    const page = placePage(place("elm-county"), state, TODAY);
    const people = page.sections.flatMap((section) =>
      section.people.map((person) => person.slug),
    );
    expect(people[0]).toBe("cody-county-elm-county-ar");
    expect(people).not.toContain("pat-placeholder-elm-springs-ar");
    expect(page.covering.map((person) => person.name)).toEqual(["Jo Judge"]);
    expect(page.cities.map((link) => link.href)).toEqual([
      "/officials/state/ar/elm-springs/",
    ]);
    expect(page.schools).toHaveLength(1);
  });

  it("keeps an official whose office belongs to another level", () => {
    const odd = indexStateFile({
      ...STATE_FIXTURE,
      officials: [
        { ...local("cody-county-elm-county-ar"), office: "treasurer" },
      ],
    });
    expect(
      placePage(place("elm-county"), odd, TODAY).sections.flatMap((section) =>
        section.people.map((person) => person.name),
      ),
    ).toEqual(["Cody County"]);
  });

  it("names a council by its title and rows by seat", () => {
    const body = placePage(place("elm-county"), state, TODAY).sections.find(
      (section) => section.id === "body",
    )!;
    expect(body.heading).toBe("Justices of the Peace");
    expect(body.people.map((person) => person.role)).toEqual([
      "District 1",
      "District 2",
      "District 10",
    ]);
  });

  it("shows a number everyone shares once", () => {
    const shared = indexStateFile({
      ...STATE_FIXTURE,
      officials: STATE_FIXTURE.officials.map((official) => ({
        ...official,
        phone: "479-555-0199",
      })),
    });
    const page = placePage(place("elm-county"), shared, TODAY);
    expect(page.phone).toBe("479-555-0199");
    expect(
      page.sections.flatMap((s) => s.people).some((person) => person.phone),
    ).toBe(false);
  });

  it("links a city to its county", () => {
    expect(placePage(place("elm-springs"), state, TODAY).counties).toEqual([
      { name: "Elm County", href: "/officials/state/ar/elm-county/" },
    ]);
  });
});

describe("colleagues", () => {
  it("come from the same place, or the same statewide office", () => {
    expect(
      localColleagues(local("pat-placeholder-elm-springs-ar"), state),
    ).toMatchObject({
      heading: "Also serving Elm Springs",
      href: "/officials/state/ar/elm-springs/",
    });
    const senator = localColleagues(local("sal-senator-ar"), state);
    expect(senator.people.map((person) => person.name)).toEqual(["Tess Tenth"]);
    expect(senator.href).toBe("/officials/state/ar/#state-senate");
  });

  it("never include the person themself", () => {
    const [dana] = OFFICIALS_FIXTURE.officials;
    expect(
      federalColleagues(dana, OFFICIALS_FIXTURE)?.people.map((p) => p.slug),
    ).not.toContain(dana.slug);
    const president = OFFICIALS_FIXTURE.officials[3];
    expect(federalColleagues(president, OFFICIALS_FIXTURE)).toBeNull();
  });
});

describe("listText", () => {
  it("joins with and", () => {
    expect(listText(["a"])).toBe("a");
    expect(listText(["a", "b"])).toBe("a and b");
    expect(listText(["a", "b", "c"])).toBe("a, b and c");
  });
});
