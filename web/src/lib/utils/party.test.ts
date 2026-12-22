import { describe, expect, it } from "vitest";
import {
  nameWithParty,
  partyAbbr,
  partyBadgeClass,
  partyRing,
  partyKey,
} from "./party";

describe("party utilities", () => {
  describe("partyAbbr", () => {
    it("returns ? for empty values", () => {
      expect(partyAbbr(undefined)).toBe("?");
      expect(partyAbbr("")).toBe("?");
    });

    it("identifies Democratic party variants", () => {
      expect(partyAbbr("Democratic")).toBe("D");
      expect(partyAbbr("democrat")).toBe("D");
      expect(partyAbbr("DFL")).toBe("D");
      expect(partyAbbr("d")).toBe("D");
    });

    it("identifies Republican party variants", () => {
      expect(partyAbbr("Republican")).toBe("R");
      expect(partyAbbr("republican")).toBe("R");
      expect(partyAbbr("GOP")).toBe("R");
      expect(partyAbbr("r")).toBe("R");
    });

    it("identifies Independent variants", () => {
      expect(partyAbbr("Independent")).toBe("I");
      expect(partyAbbr("i")).toBe("I");
    });

    it("identifies Green variants", () => {
      expect(partyAbbr("Green")).toBe("G");
      expect(partyAbbr("g")).toBe("G");
    });

    it("identifies Libertarian variants", () => {
      expect(partyAbbr("Libertarian")).toBe("L");
      expect(partyAbbr("l")).toBe("L");
    });

    // A single letter would read as a known party ("Reform" -> "R" looks
    // Republican, "Legal Marijuana Now" -> "L" looks Libertarian).
    it("never collapses other parties to a known party's letter", () => {
      expect(partyAbbr("Constitution")).toBe("Con");
      expect(partyAbbr("Reform")).toBe("Ref");
      expect(partyAbbr("Legal Marijuana Now")).toBe("LMN");
      expect(partyAbbr("Party for Socialism and Liberation")).toBe("PSL");
    });
  });

  describe("partyBadgeClass", () => {
    it("returns gray style for undefined", () => {
      const cls = partyBadgeClass(undefined);
      expect(cls).toContain("bg-gray-100");
    });

    it("returns blue style for Democrats", () => {
      expect(partyBadgeClass("Democratic")).toContain("bg-blue-100");
      expect(partyBadgeClass("d")).toContain("bg-blue-100");
    });

    it("returns red style for Republicans", () => {
      expect(partyBadgeClass("Republican")).toContain("bg-red-100");
      expect(partyBadgeClass("r")).toContain("bg-red-100");
    });

    it("returns purple style for Independents", () => {
      expect(partyBadgeClass("Independent")).toContain("bg-purple-100");
      expect(partyBadgeClass("i")).toContain("bg-purple-100");
    });

    it("returns amber style for Libertarians", () => {
      expect(partyBadgeClass("Libertarian")).toContain("bg-amber-100");
      expect(partyBadgeClass("l")).toContain("bg-amber-100");
    });

    it("returns emerald style for Greens", () => {
      expect(partyBadgeClass("Green")).toContain("bg-emerald-100");
      expect(partyBadgeClass("g")).toContain("bg-emerald-100");
    });
  });

  describe("partyRing", () => {
    it("returns gray style for undefined", () => {
      expect(partyRing(undefined)).toBe("ring-gray-300");
    });

    it("returns blue style for Democrats", () => {
      expect(partyRing("Democratic")).toBe("ring-blue-500");
      expect(partyRing("d")).toBe("ring-blue-500");
    });

    it("returns red style for Republicans", () => {
      expect(partyRing("Republican")).toBe("ring-red-500");
      expect(partyRing("r")).toBe("ring-red-500");
    });
  });

  it("adds the party abbreviation to a name", () => {
    expect(nameWithParty("Ann Lee", "Democratic")).toBe("Ann Lee (D)");
    expect(nameWithParty("Ann Lee", null)).toBe("Ann Lee");
  });

  describe("consistency across helpers", () => {
    const INDEPENDENT_LABELS = ["Independent", "independent", "i", "I"];

    it.each(INDEPENDENT_LABELS)(
      "gives %s the independent treatment in every helper",
      (label) => {
        expect(partyKey(label)).toBe("ind");
        expect(partyAbbr(label)).toBe("I");
        expect(partyBadgeClass(label)).toContain("purple");
        expect(partyRing(label)).toBe("ring-purple-500");
      },
    );

    it.each([
      ["Democratic", "dem"],
      ["Republican", "rep"],
      ["Independent", "ind"],
      ["Green", "grn"],
      ["Libertarian", "lib"],
      ["Nonpartisan", "ind"],
      ["No Party Preference", "ind"],
      ["Unaffiliated", "ind"],
      ["Independent Party", "ind"],
      ["dem", "dem"],
      ["rep", "rep"],
      ["Undeclared", "other"],
      // California's American Independent Party is a right-wing party, not a
      // label for having no party.
      ["American Independent", "other"],
      ["American Independent Party", "other"],
      ["Independence Party", "other"],
    ])("classifies %s as %s", (label, key) => {
      expect(partyKey(label)).toBe(key);
    });

    it("does not render an American Independent nominee as an independent", () => {
      expect(partyAbbr("American Independent Party")).toBe("AIP");
      expect(partyBadgeClass("American Independent Party")).not.toContain(
        "purple",
      );
      expect(partyRing("American Independent Party")).toBe("ring-gray-400");
    });

    it("never leaves a recognised party without a ring or avatar colour", () => {
      // A party the classifier knows but a helper forgot would fall through to
      // undefined and render an unstyled element.
      for (const label of [
        "Democratic",
        "Republican",
        "Independent",
        "Green",
        "Libertarian",
        "Constitution",
      ]) {
        expect(partyRing(label)).toMatch(/^ring-/);
        expect(partyBadgeClass(label)).toContain("bg-");
        expect(partyAbbr(label)).not.toBe("");
      }
    });

    it("keeps an absent party distinct from an unrecognised one", () => {
      // Nothing claimed vs. claimed-but-unknown are different states and the
      // avatar reflects that; collapsing them would lose the distinction.
      expect(partyRing(undefined)).not.toBe(partyRing("Constitution"));
    });
  });
});
