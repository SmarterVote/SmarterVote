/**
 * Deploy-time preparation of the published race files synced into static/.
 *
 * Run by .github/workflows/cloudflare-deploy.yaml right after the GCS sync:
 *
 *   1. Writes static/forecast/<race_id>.json: just the forecast fields the
 *      /forecast/ analysis drawer reads, so expanding a card no longer pulls
 *      the full race file (candidates, issues, sources, reviews).
 *   2. Writes static/races/<race_id>/<slug>/index.html redirect stubs for
 *      candidates a pipeline run recorded as not running
 *      (pipeline_state.race_identity.known_ineligible_or_not_running) who are
 *      no longer on the published roster, so shared links to their old pages
 *      land on the race overview instead of a 404. Stubs rather than
 *      _redirects rules: there are thousands of these, and Cloudflare Pages
 *      caps _redirects at 2,000 static rules.
 *   3. Strips the internal pipeline fields the public site never reads
 *      (pipeline_state, agent_metrics, run_audit) from every served copy,
 *      research on sitting officials (static/official_research/) included.
 *
 * Step 2 must read pipeline_state before step 3 removes it.
 *
 * Usage: node scripts/prepare-public-data.mjs [staticDir]
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { candidateSlug } from "./generate-sitemap.mjs";

export const PRIVATE_KEYS = ["pipeline_state", "agent_metrics", "run_audit"];

/**
 * Forecast fields the analysis drawer reads (ForecastRaceCard). Kept in sync
 * with FORECAST_DETAIL_FIELDS in src/lib/prerenderData.ts by a parity test.
 */
export const FORECAST_DETAIL_FIELDS = [
  "rationale",
  "key_reasons",
  "uncertainty",
  "market_signals",
  "evidence_lineage",
  "source_urls",
  "panel",
  "panel_spread",
  "model",
  "generated_at",
];

/** Directory, relative to the static root, holding the per-race payloads. */
export const FORECAST_DIR = "forecast";

/** Directory, relative to the static root, holding research on sitting officials. */
export const OFFICIAL_RESEARCH_DIR = "official_research";

const NON_RACE_FILES = new Set([
  "summaries.json",
  "chamber_forecasts.json",
  "results.json",
]);
/** Child routes of /races/<race>/ that are not candidate pages. */
const RESERVED_CANDIDATE_SLUGS = new Set(["compare"]);
const RACE_ID_PATTERN = /^[a-z0-9][a-z0-9_-]{0,99}$/;
const SAFE_SLUG_PATTERN = /^[a-z0-9][a-z0-9-]*$/;

/**
 * Pre-accent-folding slug, mirroring legacyCandidateSlug in
 * src/lib/utils/format.ts. Candidate pages still answer on it.
 * @param {string} name
 */
export function legacyCandidateSlug(name) {
  return String(name)
    .toLowerCase()
    .replace(/[^a-z0-9]/g, "-")
    .replace(/-+/g, "-")
    .replace(/^-|-$/g, "");
}

/** @param {unknown} value */
function isObject(value) {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

/**
 * The drawer payload for one race, or null when it has no forecast.
 * `updated_utc` lets the client detect a payload older than the race it is
 * showing (e.g. when VITE_PUBLIC_DATA_URL serves fresher data) and fall back.
 * @param {Record<string, any>} race
 */
export function forecastDetailsPayload(race) {
  if (!isObject(race) || !isObject(race.forecast)) return null;
  /** @type {Record<string, unknown>} */
  const forecast = {};
  for (const key of FORECAST_DETAIL_FIELDS) {
    if (race.forecast[key] !== undefined) forecast[key] = race.forecast[key];
  }
  return { id: race.id, updated_utc: race.updated_utc, forecast };
}

/** Longest bare name kept from a not-running entry, in words. */
const MAX_NAME_WORDS = 6;

/**
 * The candidate name inside a not-running entry. The pipeline often records
 * a reason after the name ("Cori Bush (D) - lost Democratic primary",
 * "Brian Shortsleeve — lost the September 1 primary ... Sources: https://..."),
 * which slugged whole produced paths no candidate page ever had, one of them
 * too long to be a file name (ENAMETOOLONG failed the deploy). Returns null
 * when what is left still does not look like a name.
 * @param {unknown} entry
 * @returns {string | null}
 */
export function removedCandidateName(entry) {
  if (typeof entry !== "string") return null;
  const name = entry.split(/\s*(?:\(|\[|;|:| [-–—] )/u)[0].trim();
  if (!name || name.split(/\s+/).length > MAX_NAME_WORDS) return null;
  return /\d|\bhttps?\b|www\./i.test(name) ? null : name;
}

/**
 * Slugs of candidates the pipeline recorded as not running whose pages are
 * gone from the published roster. Slugs that still address a published
 * candidate (current or legacy scheme, withdrawn included) are skipped so a
 * stub never stands in for a live page.
 * @param {Record<string, any>} race
 * @returns {string[]}
 */
export function removedCandidateSlugs(race) {
  if (!isObject(race) || !RACE_ID_PATTERN.test(String(race.id ?? "")))
    return [];
  const identity = isObject(race.pipeline_state)
    ? race.pipeline_state.race_identity
    : null;
  const removed = isObject(identity)
    ? identity.known_ineligible_or_not_running
    : null;
  if (!Array.isArray(removed) || removed.length === 0) return [];

  const live = new Set(RESERVED_CANDIDATE_SLUGS);
  for (const candidate of Array.isArray(race.candidates)
    ? race.candidates
    : []) {
    const name = isObject(candidate) ? String(candidate.name ?? "") : "";
    if (!name.trim()) continue;
    live.add(candidateSlug(name));
    live.add(legacyCandidateSlug(name));
  }

  const slugs = new Set();
  for (const entry of removed) {
    const name = removedCandidateName(entry);
    if (!name) continue;
    for (const slug of [candidateSlug(name), legacyCandidateSlug(name)]) {
      if (slug && SAFE_SLUG_PATTERN.test(slug) && !live.has(slug))
        slugs.add(slug);
    }
  }
  return [...slugs].sort();
}

/**
 * A static page that sends visitors (and crawlers, which treat an immediate
 * meta refresh as a permanent redirect) to `target`.
 * @param {string} target site-relative path
 */
export function redirectStubHtml(target) {
  return `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="robots" content="noindex">
<meta http-equiv="refresh" content="0; url=${target}">
<link rel="canonical" href="${target}">
<title>Candidate no longer on the ballot</title>
</head>
<body>
<p>This candidate is no longer on the ballot. <a href="${target}">See the race overview</a>.</p>
</body>
</html>
`;
}

/**
 * Write redirect stubs for a race's removed candidates under
 * `<staticDir>/races/<race_id>/<slug>/index.html`, never overwriting a file
 * that is already there. Returns the number written.
 * @param {string} staticDir
 * @param {Record<string, any>} race
 */
export function writeRemovedCandidateStubs(staticDir, race) {
  let written = 0;
  const target = `/races/${race.id}/`;
  for (const slug of removedCandidateSlugs(race)) {
    const dir = path.join(staticDir, "races", String(race.id), slug);
    const file = path.join(dir, "index.html");
    if (fs.existsSync(file)) continue;
    fs.mkdirSync(dir, { recursive: true });
    fs.writeFileSync(file, redirectStubHtml(target));
    written += 1;
  }
  return written;
}

/** @param {any} d */
function stripPrivate(d) {
  if (isObject(d)) {
    for (const key of PRIVATE_KEYS) delete d[key];
  }
}

/**
 * Strip internal fields from published research on officials. No directory or
 * no files is fine. A file whose slug is not its own name stops the build.
 * @param {string} staticDir
 */
export function prepareOfficialResearch(staticDir) {
  const dir = path.join(staticDir, OFFICIAL_RESEARCH_DIR);
  if (!fs.existsSync(dir)) return 0;
  const files = fs.readdirSync(dir).filter((file) => file.endsWith(".json"));
  for (const file of files) {
    const filePath = path.join(dir, file);
    const data = JSON.parse(fs.readFileSync(filePath, "utf8"));
    if (!isObject(data) || `${data.slug}.json` !== file)
      throw new Error(`Unexpected official research file ${file}`);
    stripPrivate(data);
    fs.writeFileSync(filePath, JSON.stringify(data));
  }
  return files.length;
}

/**
 * Prepare every published JSON file in `staticDir` in place.
 * @param {string} staticDir
 * @param {{ log?: (message: string) => void }} [options]
 */
export function preparePublicData(staticDir, { log = console.log } = {}) {
  const forecastDir = path.join(staticDir, FORECAST_DIR);
  let forecasts = 0;
  let stubs = 0;

  for (const file of fs.readdirSync(staticDir).sort()) {
    if (
      !file.endsWith(".json") ||
      file === "chamber_forecasts.json" ||
      file === "results.json"
    )
      continue;
    const filePath = path.join(staticDir, file);
    const data = JSON.parse(fs.readFileSync(filePath, "utf8"));

    if (file === "summaries.json") {
      // summaries.json entries carry agent_metrics (run cost, model, token
      // counts) for the admin API; strip it from the public index too.
      const entries = Array.isArray(data)
        ? data
        : Array.isArray(data?.races)
          ? data.races
          : null;
      if (!entries) throw new Error("Unexpected summaries.json shape");
      entries.forEach(stripPrivate);
    } else if (!isObject(data)) {
      continue;
    } else {
      if (!NON_RACE_FILES.has(file) && RACE_ID_PATTERN.test(String(data.id))) {
        stubs += writeRemovedCandidateStubs(staticDir, data);
        const payload = forecastDetailsPayload(data);
        if (payload) {
          fs.mkdirSync(forecastDir, { recursive: true });
          fs.writeFileSync(
            path.join(forecastDir, `${data.id}.json`),
            JSON.stringify(payload),
          );
          forecasts += 1;
        }
      }
      stripPrivate(data);
    }
    fs.writeFileSync(filePath, JSON.stringify(data));
  }

  const officials = prepareOfficialResearch(staticDir);
  if (officials) log(`Prepared research on ${officials} officials.`);

  log(
    `Wrote ${forecasts} forecast payloads and ${stubs} removed-candidate redirect pages.`,
  );
  return { forecasts, redirectStubs: stubs };
}

if (
  process.argv[1] &&
  path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)
) {
  preparePublicData(path.resolve(process.argv[2] || "static"));
}
