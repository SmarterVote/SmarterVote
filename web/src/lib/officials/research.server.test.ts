import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { loadOfficialResearch } from "./research.server";
import { makeOfficial } from "./__fixtures__/officials";
import { makeResearchDocument, STATE_FIXTURE } from "./__fixtures__/state";

vi.mock("$lib/prerenderData", () => ({
  loadPrerenderSummaries: async () => [],
  loadPrerenderRace: async () => {
    throw new Error("no race should be read");
  },
}));

const official = STATE_FIXTURE.officials.find(
  ({ slug }) => slug === "cody-county-elm-county-ar",
)!;
let dir: string;

beforeEach(() => {
  dir = mkdtempSync(join(tmpdir(), "official-research-"));
  vi.spyOn(console, "error").mockImplementation(() => {});
});
afterEach(() => {
  rmSync(dir, { recursive: true });
  vi.restoreAllMocks();
});

const save = (slug: string, text: string) =>
  writeFileSync(join(dir, `${slug}.json`), text);
const load = (person: Parameters<typeof loadOfficialResearch>[0] = official) =>
  loadOfficialResearch(person, fetch, dir);

describe("loadOfficialResearch", () => {
  it("uses the document written about the official", async () => {
    save(official.slug, JSON.stringify(makeResearchDocument()));
    expect(await load()).toMatchObject({
      status: "found",
      research: { origin: { kind: "office" } },
    });
  });

  it("says nobody has researched them when there is no document", async () => {
    expect(await load()).toEqual({ status: "none" });
    expect(await load(makeOfficial())).toEqual({ status: "none" });
  });

  it("never shows a document about someone else, or calls it missing", async () => {
    save(
      official.slug,
      JSON.stringify(makeResearchDocument({ name: "Kit Other" })),
    );
    expect(await load()).toEqual({ status: "unavailable", href: null });
  });

  it("reports a damaged document as unavailable", async () => {
    save("dana-example", "{");
    expect(await load(makeOfficial())).toEqual({
      status: "unavailable",
      href: null,
    });
  });
});
