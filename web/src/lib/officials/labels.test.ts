import { describe, expect, it } from "vitest";
import type { OfficialOffice } from "./types";
import { officeLabel, officialStateName, seatCode } from "./labels";
import { officialPath } from "./paths";

const seat = (
  office: OfficialOffice,
  state: string | null = null,
  district: number | null = null,
) => ({ office, state, district });

describe("office labels", () => {
  it.each([
    [seat("us_house", "GA", 5), "U.S. Representative, Georgia's 5th District"],
    [seat("us_house", "TX", 23), "U.S. Representative, Texas's 23rd District"],
    [
      seat("us_house", "CA", 12),
      "U.S. Representative, California's 12th District",
    ],
    [
      seat("us_house", "AK", 0),
      "U.S. Representative, Alaska's At-Large District",
    ],
    [seat("us_house", "GA", null), "U.S. Representative, Georgia"],
    [
      seat("us_house", "DC", 0),
      "Delegate to the U.S. House, District of Columbia",
    ],
    [seat("us_house", "GU", 0), "Delegate to the U.S. House, Guam"],
    [seat("us_house", "PR", 0), "Resident Commissioner, Puerto Rico"],
    [seat("us_senate", "OH"), "U.S. Senator, Ohio"],
    [seat("governor", "TX"), "Governor of Texas"],
    [seat("governor", "VI"), "Governor of the U.S. Virgin Islands"],
    [seat("president"), "President of the United States"],
    [seat("vice_president"), "Vice President of the United States"],
  ])("%o is %s", (input, label) => {
    expect(officeLabel(input)).toBe(label);
  });

  it.each([
    [seat("us_house", "GA", 5), "GA-5"],
    [seat("us_house", "AK", 0), "AK-AL"],
    [seat("us_house", "GU", 0), "GU"],
    [seat("us_senate", "OH"), "OH"],
    [seat("president"), ""],
  ])("%o has code %s", (input, code) => {
    expect(seatCode(input)).toBe(code);
  });

  it("names states and territories", () => {
    expect(officialStateName("GA")).toBe("Georgia");
    expect(officialStateName("AS")).toBe("American Samoa");
    expect(officialStateName(null)).toBeNull();
  });

  it("builds the profile path with a trailing slash", () => {
    expect(officialPath("dana-example")).toBe("/officials/dana-example/");
  });
});
