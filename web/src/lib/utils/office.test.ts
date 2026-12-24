import { describe, expect, it } from "vitest";
import {
  classifyOffice,
  isFederalOffice,
  officeDisplayName,
  officeShortName,
  type OfficeKind,
} from "./office";

const OFFICES: [string, OfficeKind, short: string | null][] = [
  ["U.S. Senate", "senate", "Senate"],
  ["US Senate", "senate", "Senate"],
  ["United States Senate", "senate", "Senate"],
  ["UNITED STATES SENATE", "senate", "Senate"],
  ["Senate", "senate", "Senate"],
  ["U.S. Senator", "senate", "Senate"],
  ["U.S. House", "house", "House"],
  ["U.S. House of Representatives", "house", "House"],
  ["United States House", "house", "House"],
  ["United States House of Representatives", "house", "House"],
  ["U.S. Representative", "house", "House"],
  ["Congress", "house", "House"],
  ["Governor", "governor", "Governor"],
  ["Governor of Georgia", "governor", "Governor"],
  ["Gubernatorial", "governor", "Governor"],
  ["Governor and Lieutenant Governor", "governor", "Governor"],
  ["Governor and Lieutenant Governor of Maryland", "governor", "Governor"],
  ["Lieutenant Governor of Texas", "lieutenant_governor", "Lt. Governor"],
  ["President", "president", "President"],
  ["President of the United States", "president", "President"],
  ["State Senate", "state_senate", "State Senate"],
  ["Arkansas State Senate", "state_senate", "State Senate"],
  ["Georgia State Senate District 5", "state_senate", "State Senate"],
  ["State Senator", "state_senate", "State Senate"],
  ["State House", "state_house", "State House"],
  ["State House of Representatives", "state_house", "State House"],
  ["Arkansas State Representative, District 12", "state_house", "State House"],
  ["Virginia House of Delegates", "state_house", "State House"],
  ["State Assembly", "state_house", "State House"],
  ["General Assembly", "state_house", "State House"],
  ["Attorney General", "statewide", "Atty. General"],
  ["Secretary of State", "statewide", "Sec. of State"],
  ["Railroad Commissioner", "statewide", null],
  ["Supreme Court associate justice", "statewide", null],
  ["Arkansas Supreme Court associate justice", "statewide", null],
  ["County Judge", "local", null],
  ["County Coroner", "local", null],
  ["County Executive", "local", null],
  ["County Attorney", "local", null],
  ["City Council", "local", null],
  ["City Council President", "local", null],
  ["School Board", "local", null],
  ["Mayor", "local", null],
  ["Mayor of Little Rock", "local", null],
  ["", "other", null],
  ["Coroner", "other", null],
];

describe("office classification", () => {
  it.each(OFFICES)("%j is %s", (office, kind, short) => {
    expect(classifyOffice(office)).toBe(kind);
    expect(officeShortName(office)).toBe(short);
    expect(isFederalOffice(office)).toBe(
      ["president", "senate", "house"].includes(kind),
    );
  });

  it("classifies race ids by the same words", () => {
    expect(classifyOffice("tx-house-12-2026")).toBe("house");
    expect(classifyOffice("ar-state-senate-5-2026")).toBe("state_senate");
  });

  it("keeps the published wording of offices without a standard name", () => {
    expect(officeDisplayName("Arkansas State Senate District 5")).toBe(
      "Arkansas State Senate District 5",
    );
    expect(officeDisplayName(" Mayor ")).toBe("Mayor");
    expect(officeDisplayName(null)).toBe("");
  });
});
