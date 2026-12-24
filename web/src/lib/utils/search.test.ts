import { describe, expect, it } from "vitest";
import { getSearchTokens, matchesSearchDoc, prepareSearchDoc } from "./search";

const matches = (query: string, ...fields: string[]) =>
  matchesSearchDoc(getSearchTokens(query), prepareSearchDoc(...fields));

describe("matchesSearchDoc", () => {
  it("matches words regardless of their order in a race title", () => {
    expect(matches("Texas Senate", "2026 U.S. Senate election in Texas")).toBe(
      true,
    );
  });

  it("matches a candidate using candidate and race fields together", () => {
    expect(
      matches(
        "Talarico Texas",
        "James Talarico",
        "Democratic",
        "2026 U.S. Senate election in Texas",
      ),
    ).toBe(true);
  });

  it("normalizes punctuation and accents", () => {
    expect(matches("Jose US", "José", "U.S. House")).toBe(true);
  });

  it("does not match short terms inside unrelated words", () => {
    expect(matches("US", "State House")).toBe(false);
  });

  it("requires every query term", () => {
    expect(matches("Texas Florida", "Texas Senate")).toBe(false);
  });
});

describe("state abbreviation search", () => {
  it("matches a race by its two-letter state code", () => {
    expect(matches("tx senate", "2026 U.S. Senate election in Texas")).toBe(
      true,
    );
  });

  it("expands multi-word states", () => {
    expect(matches("nh", "2026 U.S. Senate election in New Hampshire")).toBe(
      true,
    );
  });

  it("still matches the full state name", () => {
    expect(matches("texas senate", "2026 U.S. Senate election in Texas")).toBe(
      true,
    );
  });

  it("does not let an abbreviation match an unrelated state", () => {
    expect(matches("tx", "2026 U.S. Senate election in Georgia")).toBe(false);
  });

  it("requires every term, so a wrong state code fails the whole query", () => {
    expect(matches("tx governor", "2026 Georgia gubernatorial election")).toBe(
      false,
    );
  });
});
