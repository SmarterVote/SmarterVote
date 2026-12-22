/** Reads the research shown on a profile, at build time. */
import { readFile } from "node:fs/promises";
import path from "node:path";
import { loadOfficials } from "./data.server";
import {
  documentResearch,
  officialResearchPayload,
  researchIsAbout,
  type OfficialResearchState,
} from "./profile";
import { matchOfficialResearch } from "./research";
import type { OfficialResearchDocument } from "./research-types";
import type { StateOfficial } from "./state-types";
import type { Official } from "./types";
import { loadPrerenderRace, loadPrerenderSummaries } from "$lib/prerenderData";

/** Under static/, written by the officials pipeline, one file per person. */
const DOCUMENT_DIR = path.resolve("static", "official_research");

/** Null when nobody has researched this official in office. */
async function readDocument(
  slug: string,
  dir: string,
): Promise<OfficialResearchDocument | null> {
  let text: string;
  try {
    text = await readFile(
      path.join(dir, `${encodeURIComponent(slug)}.json`),
      "utf8",
    );
  } catch (err) {
    if ((err as NodeJS.ErrnoException).code === "ENOENT") return null;
    throw err;
  }
  return JSON.parse(text) as OfficialResearchDocument;
}

/**
 * Research written about them in office, else as a 2026 candidate. A document
 * that is unreadable or about someone else is never shown, and never reported
 * as "not researched" either.
 */
export async function loadOfficialResearch(
  official: Official | StateOfficial,
  fetchFn: typeof fetch,
  dir = DOCUMENT_DIR,
): Promise<OfficialResearchState> {
  let fallback: OfficialResearchState = { status: "none" };
  try {
    const doc = await readDocument(official.slug, dir);
    if (doc) {
      if (researchIsAbout(doc, official))
        return { status: "found", research: documentResearch(doc) };
      throw new Error(`the document is about "${doc.name}"`);
    }
  } catch (err) {
    console.error(`Ignored the research document for ${official.slug}:`, err);
    fallback = { status: "unavailable", href: null };
  }
  // Campaign research is matched under the federal contract only.
  if ("jurisdiction_id" in official) return fallback;
  const race = await loadRaceResearch(official, fetchFn);
  return race.status === "none" ? fallback : race;
}

async function loadRaceResearch(
  official: Official,
  fetchFn: typeof fetch,
): Promise<OfficialResearchState> {
  let href: string | null = null;
  try {
    const match = matchOfficialResearch(
      official,
      await loadPrerenderSummaries(fetchFn),
      loadOfficials().officials,
    );
    if (!match) return { status: "none" };
    href = `/races/${match.raceId}/${match.candidateSlug}/`;
    const research = officialResearchPayload(
      await loadPrerenderRace(match.raceId, fetchFn),
      match.candidateSlug,
    );
    if (research) return { status: "found", research };
    // The summary lists someone the race file does not: trust neither.
    return { status: "unavailable", href: `/races/${match.raceId}/` };
  } catch (err) {
    console.error(`Failed to load research for ${official.slug}:`, err);
    return { status: "unavailable", href };
  }
}
