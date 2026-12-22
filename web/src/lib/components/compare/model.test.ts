import { describe, expect, it } from "vitest";
import type { Candidate, Race } from "$lib/types";
import { buildComparison, stanceCell } from "./model";

const source = { url: "https://example.com", type: "news", title: "Source" };
const candidate = (
  name: string,
  party: string,
  issues: Record<string, unknown>,
) => ({ name, party, issues }) as unknown as Candidate;

const ann = candidate("Ann Lee", "Democratic", {
  Healthcare: { stance: "Expand coverage.", sources: [source] },
  Economy: { stance: "No public position found", sources: [] },
});
const bob = candidate("Bob Ray", "Republican", {
  Healthcare: { stance: "No public position found", sources: [] },
  Immigration: { stance: "Secure the border.", sources: [] },
});
const race = {
  id: "x",
  candidates: [bob, ann, ann, { ...bob, name: "Cy Fox", withdrawn: true }],
  forecast: {
    rating: "lean_d",
    party_probabilities: { Democratic: 0.605, Republican: 0.395 },
  },
} as unknown as Race;

describe("buildComparison", () => {
  it("lists the field once, without withdrawn candidates", () => {
    expect(buildComparison(race, [ann, bob]).field.map((c) => c.name)).toEqual([
      "Ann Lee",
      "Bob Ray",
    ]);
  });

  it("splits issues into stated, sourced, and checked without a position", () => {
    const model = buildComparison(race, [ann, bob]);
    expect(model.positionIssues).toEqual(["Healthcare", "Immigration"]);
    expect(model.sourcedIssues).toEqual(["Healthcare"]);
    expect(model.noPositionIssues).toEqual(["Economy"]);
  });

  it("aligns probability labels with the compared candidates", () => {
    const outsider = candidate("Di Orr", "Green", {});
    const { probabilityLabels } = buildComparison(race, [outsider, ann, bob]);
    expect(probabilityLabels[0]).toBeNull();
    expect(
      probabilityLabels.slice(1).map((label) => Number.parseInt(label ?? "")),
    ).toEqual([61, 39]);
  });

  it("hides the forecast of an uncontested race", () => {
    expect(buildComparison(race, [ann]).showForecast).toBe(true);
    expect(
      buildComparison({ ...race, contest_stage: "uncontested" } as Race, [ann])
        .showForecast,
    ).toBe(false);
  });
});

it("tells an unresearched issue from one with no stated position", () => {
  expect(stanceCell(ann, "Economy")).toMatchObject({ noPosition: true });
  expect(stanceCell(ann, "Immigration")).toEqual({
    stance: undefined,
    text: "",
    noPosition: false,
  });
});
