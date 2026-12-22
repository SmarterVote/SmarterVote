import { describe, expect, it } from "vitest";
import {
  areasFromQuery,
  areasFromResponse,
  areasQuery,
  matchPlace,
} from "./areas";
import { parseCensusProxyResponse } from "$lib/services/electionLookup";

/** The races-api answer for Fayetteville, Arkansas, city hall. */
const CITY_HALL = {
  state: "Arkansas",
  congressional_district: { CD120: "03", GEOID: "0503", BASENAME: "3" },
  county: { geoid: "05143", name: "Washington County", basename: "Washington" },
  place: {
    geoid: "0523290",
    name: "Fayetteville city",
    basename: "Fayetteville",
  },
  school_districts: [
    { geoid: "0506120", name: "Fayetteville School District" },
  ],
  state_senate_district: { name: "State Senate District 30", basename: "30" },
  state_house_district: { name: "State House District 21", basename: "21" },
};

describe("areas", () => {
  it("survive the trip from the lookup through the link", () => {
    const { areas } = parseCensusProxyResponse(CITY_HALL)!;
    expect(areas).toEqual({
      senate: "30",
      house: "21",
      county: "washington-county",
      city: "fayetteville",
      schools: ["fayetteville-school-district"],
    });
    const query = areasQuery("03", areas);
    expect(query).toBe(
      "district=03&senate=30&house=21&county=washington-county&city=fayetteville&school=fayetteville-school-district",
    );
    expect(areasFromQuery(new URLSearchParams(query))).toEqual(areas);
  });

  it("are absent when the API is older", () => {
    const { state, congressional_district } = CITY_HALL;
    expect(parseCensusProxyResponse({ state, congressional_district })).toEqual(
      { state: "Arkansas", congressionalDistrict: "03" },
    );
    expect(areasQuery("03")).toBe("district=03");
    expect(areasFromQuery(new URLSearchParams("district=03"))).toBeNull();
  });

  it("tell outside city limits from not said", () => {
    expect(areasFromResponse({ ...CITY_HALL, place: null })?.city).toBe("none");
    expect(
      areasFromResponse({ ...CITY_HALL, place: undefined })?.city,
    ).toBeNull();
  });

  it("ignore anything in a link that is not an id", () => {
    expect(
      areasFromQuery(
        new URLSearchParams({
          county: "elm-county",
          city: "1 Main St",
          senate: "<b>",
        }),
      ),
    ).toEqual({
      senate: null,
      house: null,
      county: "elm-county",
      city: null,
      schools: [],
    });
  });
});

describe("matchPlace", () => {
  it("allows for the Census spelling a name another way", () => {
    expect(matchPlace([["la-grange", "La Grange"]], "lagrange")?.[1]).toBe(
      "La Grange",
    );
    expect(
      matchPlace(
        [["greenland-school-district", "Greenland School District"]],
        "greenland-public-schools",
      )?.[0],
    ).toBe("greenland-school-district");
  });

  it("does not choose between two that fit", () => {
    const two = [
      ["lakeside-schools", "A"],
      ["lakeside-public-schools", "B"],
    ] as Array<[string, string]>;
    expect(matchPlace(two, "lakeside-school-district")).toBeNull();
    expect(matchPlace(two, "elm")).toBeNull();
  });
});
