import type { Candidate, PollEntry, Race, RaceForecast } from "$lib/types";
import {
  activeCandidates,
  neutralCandidateOrder,
  uniqueCandidatesByName,
} from "$lib/utils/candidates";
import {
  parseElectionDate,
  type ElectionCalendarDate,
} from "$lib/utils/electionDate";
import {
  candidateSlug,
  formatWinProbability,
  legacyCandidateSlug,
  matchesCandidateSlug,
} from "$lib/utils/format";
import { avatarSrc } from "$lib/utils/avatar";
import { classifyOffice, isFederalOffice } from "$lib/utils/office";
import { partyKey, type PartyKey } from "$lib/utils/party";
import { raceDisplayTitle } from "$lib/utils/raceTitle";
import { canonicalRaceState } from "$lib/utils/states";
import { hostname, isExternalUrl } from "$lib/utils/url";
import { splitSentences } from "$lib/utils/stance";

export {
  comparePreview,
  isNoPositionStance,
  splitSentences,
} from "$lib/utils/stance";

export const SITE_ORIGIN = "https://smarter.vote";

const ISO_DATE = /\d{4}-\d{2}-\d{2}/g;
/** "2026-09-12 to 2026-09-15", "Sep 12 – Sep 15, 2026", "Sep 12 through 15". */
const RANGE_SEPARATOR = /\s+(?:to|through)\s+|\s*[–—]\s*/i;

function localCalendarDate(value: string): ElectionCalendarDate | null {
  const parsed = Date.parse(value);
  if (Number.isNaN(parsed)) return null;
  const date = new Date(parsed);
  return {
    year: date.getFullYear(),
    month: date.getMonth() + 1,
    day: date.getDate(),
  };
}

/** The calendar day a poll date names; a fieldwork range counts as its end date. */
export function pollCalendarDate(
  value: string | null | undefined,
): ElectionCalendarDate | null {
  const trimmed = (value ?? "").trim();
  if (!trimmed) return null;
  const direct = parseElectionDate(trimmed);
  if (direct) return direct;
  const isoDates = trimmed.match(ISO_DATE);
  if (isoDates) {
    const end = parseElectionDate(isoDates[isoDates.length - 1]);
    if (end) return end;
  }
  const parts = trimmed.split(RANGE_SEPARATOR);
  const end = parts[parts.length - 1];
  return localCalendarDate(end) ?? localCalendarDate(trimmed);
}

/** Sortable UTC day ordinal for a poll date, or null when it has no usable date. */
function pollDateOrdinal(value: string | null | undefined): number | null {
  const date = pollCalendarDate(value);
  return date ? Date.UTC(date.year, date.month - 1, date.day) : null;
}

/** Newest first, undated last: the published order says nothing about recency. */
export function sortPollsByDate<T extends Pick<PollEntry, "date">>(
  polls: readonly T[] | null | undefined,
): T[] {
  return [...(polls ?? [])]
    .map((poll, index) => ({
      poll,
      index,
      ordinal: pollDateOrdinal(poll.date),
    }))
    .sort((a, b) => {
      if (a.ordinal === null && b.ordinal === null) return a.index - b.index;
      if (a.ordinal === null) return 1;
      if (b.ordinal === null) return -1;
      return b.ordinal - a.ordinal || a.index - b.index;
    })
    .map(({ poll }) => poll);
}

/** The calendar day as written; `new Date("2026-09-14")` would shift it a day in US time zones. */
export function formatPollDate(
  value: string | null | undefined,
  options: Intl.DateTimeFormatOptions = {
    month: "short",
    day: "numeric",
    year: "numeric",
  },
): string {
  const date = pollCalendarDate(value);
  if (!date) return "";
  return new Intl.DateTimeFormat("en-US", {
    ...options,
    timeZone: "UTC",
  }).format(new Date(Date.UTC(date.year, date.month - 1, date.day, 12)));
}

/** Date label for a poll card, or the raw text when it is not a readable date. */
export function pollDateLabel(value: string | null | undefined): string {
  const formatted = formatPollDate(value);
  if (formatted) return formatted;
  const raw = (value ?? "").trim();
  return raw.length > 40 ? `${raw.slice(0, 39)}…` : raw;
}

/** Polls older than this many days show their age next to the date. */
export const POLL_AGE_NOTICE_DAYS = 60;
/** Polls fielded more than this many months before Election Day belong to a previous cycle. */
export const PREVIOUS_CYCLE_MONTHS = 18;

function utcDay(date: ElectionCalendarDate): number {
  return Date.UTC(date.year, date.month - 1, date.day);
}

/**
 * "3 months old" for a poll fielded more than POLL_AGE_NOTICE_DAYS before
 * `now`; empty for recent or undated polls.
 */
export function pollAgeLabel(
  value: string | null | undefined,
  now: Date = new Date(),
): string {
  const date = pollCalendarDate(value);
  if (!date) return "";
  const today = Date.UTC(now.getFullYear(), now.getMonth(), now.getDate());
  const days = Math.floor((today - utcDay(date)) / 86_400_000);
  if (days <= POLL_AGE_NOTICE_DAYS) return "";
  const months = Math.floor(days / 30.4375);
  if (months < 12) return `${months} months old`;
  const years = Math.floor(months / 12);
  return years === 1 ? "over a year old" : `over ${years} years old`;
}

/** True for a poll of an earlier campaign, which is never the "latest poll". */
export function isPreviousCyclePoll(
  value: string | null | undefined,
  electionDate: string | null | undefined,
): boolean {
  const poll = pollCalendarDate(value);
  const election = parseElectionDate(electionDate ?? "");
  if (!poll || !election) return false;
  const cutoff = Date.UTC(
    election.year,
    election.month - 1 - PREVIOUS_CYCLE_MONTHS,
    election.day,
  );
  return utcDay(poll) < cutoff;
}

export interface ContestStageNotice {
  kind: "uncontested" | "primary" | "ranked_choice" | "top_two" | "runoff";
  title: string;
  body: string;
}

/** Only one active candidate in a general election: nothing to forecast. */
export function isUncontestedRace(
  race: { contest_stage?: Race["contest_stage"] | null },
  activeCandidateCount: number,
): boolean {
  if (race.contest_stage === "uncontested") return true;
  return (
    activeCandidateCount === 1 && race.contest_stage === "post_primary_general"
  );
}

/** What a voter needs to know when this is not an ordinary two-way general election, or null. */
export function contestStageNotice(
  race: Pick<
    Race,
    "id" | "contest_stage" | "state" | "jurisdiction" | "office"
  >,
  activeCandidates: readonly Pick<Candidate, "name">[],
): ContestStageNotice | null {
  const state = canonicalRaceState(race);
  if (isUncontestedRace(race, activeCandidates.length)) {
    const only =
      activeCandidates.length === 1 ? activeCandidates[0].name : null;
    return {
      kind: "uncontested",
      title: "Uncontested race",
      body: `${only ? `${only} is the only candidate` : "Only one candidate is running"}, so this race won't appear on your ballot, or appears with one name, depending on state rules. There is no forecast for an uncontested race.`,
    };
  }
  if (race.contest_stage === "pre_primary") {
    if (state === "Louisiana") {
      return {
        kind: "primary",
        title: "Nov 3 is an open primary for this seat",
        body: "In Louisiana, every candidate for this seat appears on the same Nov 3 ballot, regardless of party. If no one wins a majority, the top two finishers advance to a runoff in December.",
      };
    }
    return {
      kind: "primary",
      title: "The primary hasn't happened yet",
      body: "The candidates listed are running for their party's nomination. The general-election field will be set after the primary.",
    };
  }
  if (
    race.contest_stage === "top_four_rcv" ||
    state === "Alaska" ||
    // Maine uses ranked choice for federal generals only, not state offices.
    (state === "Maine" && isFederalOffice(race.office))
  ) {
    return {
      kind: "ranked_choice",
      title: "Ranked-choice general election",
      body: `${state === "Alaska" ? "Alaska's top-four primary sent up to four candidates to this ballot, and the" : "The"} general election uses ranked-choice voting: you may rank the candidates in order of preference. If no one wins a majority of first choices, the last-place candidate is eliminated and those ballots count for their next choice, until one candidate has a majority.`,
    };
  }
  if (race.contest_stage === "top_two") {
    return {
      kind: "top_two",
      title: "Top-two general election",
      body: "The top two finishers in an all-candidate primary advanced to this ballot, so both can be from the same party.",
    };
  }
  if (race.contest_stage === "runoff") {
    return {
      kind: "runoff",
      title: "Runoff election",
      body: "No candidate won a majority in the first round, so the top finishers meet again in a runoff.",
    };
  }
  return null;
}

/**
 * 2026 Senate seats: the 33 Class II seats (senate.gov/senators/Class_II.htm)
 * plus the Class III special elections in Ohio and Florida.
 */
const SENATE_CLASS_2026: Readonly<Record<string, 2 | 3>> = {
  Alabama: 2,
  Alaska: 2,
  Arkansas: 2,
  Colorado: 2,
  Delaware: 2,
  Georgia: 2,
  Idaho: 2,
  Illinois: 2,
  Iowa: 2,
  Kansas: 2,
  Kentucky: 2,
  Louisiana: 2,
  Maine: 2,
  Massachusetts: 2,
  Michigan: 2,
  Minnesota: 2,
  Mississippi: 2,
  Montana: 2,
  Nebraska: 2,
  "New Hampshire": 2,
  "New Jersey": 2,
  "New Mexico": 2,
  "North Carolina": 2,
  Oklahoma: 2,
  Oregon: 2,
  "Rhode Island": 2,
  "South Carolina": 2,
  "South Dakota": 2,
  Tennessee: 2,
  Texas: 2,
  Virginia: 2,
  "West Virginia": 2,
  Wyoming: 2,
};
const SENATE_SPECIALS_2026: Readonly<Record<string, 3>> = {
  Ohio: 3,
  Florida: 3,
};

const ROMAN_CLASS = { 1: "I", 2: "II", 3: "III" } as const;

/** "Class II seat" / "Class III seat (special election)", or null when not in the table. */
export function senateSeatLabel(
  race: Pick<Race, "id" | "office" | "state" | "jurisdiction"> &
    Partial<Pick<Race, "election_date">>,
): string | null {
  if (classifyOffice(race.office) !== "senate") return null;
  const year =
    race.id.match(/\b(20\d{2})\b/)?.[1] ?? race.election_date?.slice(0, 4);
  if (year !== "2026") return null;
  const state = canonicalRaceState(race);
  if (!state) return null;
  const special = /(^|-)special(-|$)/.test(race.id);
  const seatClass = special
    ? SENATE_SPECIALS_2026[state]
    : SENATE_CLASS_2026[state];
  if (!seatClass) return null;
  return `Class ${ROMAN_CLASS[seatClass]} seat${special ? " (special election)" : ""}`;
}

/** True when a fetch error means the race/candidate does not exist (or was retired). */
export function isNotFoundError(error: unknown): boolean {
  const message =
    error instanceof Error
      ? error.message
      : typeof error === "string"
        ? error
        : "";
  return /\b(404|410)\b/.test(message) || /not found/i.test(message);
}

export interface ForecastHeadline {
  /** Heading text, e.g. "Toss-up", "Jane Doe favored", "No clear favorite". */
  title: string;
  /** Who the win probability belongs to, or null when the data does not say. */
  leader: string | null;
}

/** Forecast heading from the named winner, then the named party; never inferred. */
export function forecastHeadline(
  forecast: Pick<
    RaceForecast,
    "rating" | "predicted_winner_name" | "predicted_winner_party"
  >,
): ForecastHeadline {
  const name = forecast.predicted_winner_name?.trim() || "";
  const party = forecast.predicted_winner_party?.trim() || "";
  const leader = name || (party ? `${party} candidate` : null);
  if (forecast.rating === "tossup") return { title: "Toss-up", leader };
  if (name) return { title: `${name} favored`, leader };
  if (party) return { title: `${party} candidate favored`, leader };
  return { title: "No clear favorite", leader: null };
}

export interface PartyProbabilitySegment {
  party: string;
  key: PartyKey;
  value: number;
  label: string;
}

/** Whole percents that sum to exactly 100 (largest-remainder rounding). */
function allocateWholePercents(values: readonly number[]): number[] {
  const scaled = values.map((value) => value * 100);
  const allocations = scaled.map((value) => Math.floor(value + 1e-9));
  let remaining = 100 - allocations.reduce((sum, value) => sum + value, 0);
  const order = scaled
    .map((value, index) => ({ index, remainder: value - allocations[index] }))
    .sort(
      (a, b) =>
        b.remainder - a.remainder ||
        values[b.index] - values[a.index] ||
        a.index - b.index,
    );
  for (const { index } of order) {
    if (remaining <= 0) break;
    allocations[index] += 1;
    remaining -= 1;
  }
  return allocations;
}

/** Win-probability labels in input order; only a complete distribution is made to sum to 100. */
export function formatProbabilitySet(
  values: readonly (number | null | undefined)[],
): string[] {
  const numbers = values.filter(
    (value): value is number =>
      typeof value === "number" && Number.isFinite(value),
  );
  const total = numbers.reduce((sum, value) => sum + value, 0);
  const allocations =
    numbers.length === values.length && Math.abs(total - 1) <= 0.002
      ? allocateWholePercents(numbers)
      : null;
  return values.map((value, index) => {
    const percent = allocations?.[index];
    const label = formatWinProbability(value);
    // The >99% / <1% extremes of formatWinProbability still win.
    if (percent === undefined || label === ">99%" || label === "<1%") {
      return label;
    }
    if (percent <= 0) return "<1%";
    if (percent >= 100) return ">99%";
    return `${percent}%`;
  });
}

/** Every positive party probability, largest first, for the probability bar. */
export function partyProbabilitySegments(
  probabilities: Record<string, number> | null | undefined,
): PartyProbabilitySegment[] {
  const entries = Object.entries(probabilities ?? {})
    .filter(
      (entry): entry is [string, number] =>
        typeof entry[1] === "number" &&
        Number.isFinite(entry[1]) &&
        entry[1] > 0,
    )
    .sort((a, b) => b[1] - a[1]);
  const labels = formatProbabilitySet(entries.map(([, value]) => value));
  return entries.map(([party, value], index) => ({
    party,
    key: partyKey(party),
    value,
    label: labels[index],
  }));
}

/** Accessible summary of every segment in the probability bar. */
export function partyProbabilityAriaLabel(
  segments: readonly PartyProbabilitySegment[],
): string {
  if (segments.length === 0) return "No party win probabilities available";
  return `Party win probabilities: ${segments
    .map((segment) => `${segment.party} ${segment.label}`)
    .join(", ")}`;
}

function partyBucket(party: string | null | undefined): string | null {
  const trimmed = (party ?? "").trim();
  if (!trimmed) return null;
  const key = partyKey(trimmed);
  // Unrecognised parties all share the "other" key, so they only match exactly.
  return key === "other" ? `other:${trimmed.toLowerCase()}` : key;
}

/**
 * Win probability for one candidate. A party's chance is used only when they
 * are its one active candidate.
 */
export function candidateForecastProbability(
  candidate: Pick<Candidate, "name" | "party">,
  forecast: RaceForecast | null | undefined,
  activeCandidates: readonly Pick<Candidate, "name" | "party">[],
): number | undefined {
  if (!forecast) return undefined;
  if (
    forecast.predicted_winner_name &&
    forecast.predicted_winner_name === candidate.name
  ) {
    return forecast.win_probability ?? undefined;
  }
  const bucket = partyBucket(candidate.party);
  if (!bucket) return undefined;
  const sharing = activeCandidates.filter(
    (other) => partyBucket(other.party) === bucket,
  ).length;
  if (sharing > 1) return undefined;
  const match = Object.entries(forecast.party_probabilities ?? {}).find(
    ([key]) => partyBucket(key) === bucket,
  );
  return typeof match?.[1] === "number" ? match[1] : undefined;
}

export interface ResolvedCandidate {
  candidate: Candidate | null;
  others: Candidate[];
  canonicalSlug: string | null;
  /** True when the URL used an older slug scheme and should be canonicalised. */
  isLegacySlug: boolean;
}

/** Find the candidate a URL slug addresses (current or legacy slug), plus the rest of the field. */
export function resolveCandidate(
  race: Pick<Race, "candidates"> | null | undefined,
  slug: string | null | undefined,
): ResolvedCandidate {
  const all = uniqueCandidatesByName(race?.candidates);
  // A current slug always wins over another candidate's legacy slug, so a
  // name that folds onto someone else's old URL cannot hijack it.
  const candidate =
    (slug &&
      (all.find((c) => candidateSlug(c.name) === slug) ??
        all.find((c) => legacyCandidateSlug(c.name) === slug))) ||
    null;
  const others = neutralCandidateOrder(
    all.filter((c) => c !== candidate && !c.withdrawn),
  );
  const canonicalSlug = candidate ? candidateSlug(candidate.name) : null;
  return {
    candidate,
    others,
    canonicalSlug,
    isLegacySlug: !!canonicalSlug && canonicalSlug !== slug,
  };
}

/** Active candidates in a `?candidates=` list (current or legacy slugs), or all when none match. */
export function selectComparedCandidates(
  race: Pick<Race, "candidates"> | null | undefined,
  param: string | null | undefined,
): Candidate[] {
  const active = activeCandidates(race?.candidates);
  const slugs = (param ?? "")
    .split(",")
    .map((value) => value.trim())
    .filter(Boolean);
  if (slugs.length === 0) return active;
  // Each slug picks the candidate whose current slug it is; only when no one
  // owns it as a current slug does it fall back to a legacy match.
  const current = new Set(active.map((c) => candidateSlug(c.name)));
  const selected = active.filter((c) =>
    slugs.some((slug) =>
      current.has(slug)
        ? candidateSlug(c.name) === slug
        : matchesCandidateSlug(c.name, slug),
    ),
  );
  return selected.length > 0 ? selected : active;
}

const ELECTIONS_CRUMB = { name: "Elections", url: `${SITE_ORIGIN}/elections/` };

function breadcrumbList(
  url: string,
  crumbs: readonly { name: string; url: string }[],
): Record<string, unknown> {
  return {
    "@type": "BreadcrumbList",
    "@id": `${url}#breadcrumb`,
    itemListElement: crumbs.map((crumb, index) => ({
      "@type": "ListItem",
      position: index + 1,
      name: crumb.name,
      item: crumb.url,
    })),
  };
}

const SITE_ENTITY = {
  "@type": "WebSite",
  name: "Smarter.Vote",
  url: `${SITE_ORIGIN}/`,
};

/** JSON-LD for a race page. Deliberately factual: no ratings, forecasts or candidate ordering. */
export function raceJsonLd(race: Race): Record<string, unknown> {
  const url = `${SITE_ORIGIN}/races/${race.id}/`;
  const name = raceDisplayTitle(race);
  const page: Record<string, unknown> = {
    "@type": "WebPage",
    "@id": url,
    url,
    name,
    isPartOf: SITE_ENTITY,
    breadcrumb: { "@id": `${url}#breadcrumb` },
  };
  const description = cleanDisplayText(race.description);
  if (description) page.description = description;
  if (race.updated_utc) page.dateModified = race.updated_utc;
  return {
    "@context": "https://schema.org",
    "@graph": [page, breadcrumbList(url, [ELECTIONS_CRUMB, { name, url }])],
  };
}

/** Formal party name for structured data, or null for independents and blanks. */
export function politicalPartyName(
  party: string | null | undefined,
): string | null {
  const trimmed = (party ?? "").trim();
  if (!trimmed) return null;
  const key = partyKey(trimmed);
  if (key === "ind") return null;
  if (key === "dem") return "Democratic Party";
  if (key === "rep") return "Republican Party";
  if (key === "grn") return "Green Party";
  if (key === "lib") return "Libertarian Party";
  return /\bparty\b/i.test(trimmed) ? trimmed : `${trimmed} Party`;
}

/** JSON-LD for a candidate page: a ProfilePage about the Person, with breadcrumbs. */
export function candidateJsonLd(
  race: Race,
  candidate: Candidate,
): Record<string, unknown> {
  const raceUrl = `${SITE_ORIGIN}/races/${race.id}/`;
  const url = `${raceUrl}${candidateSlug(candidate.name)}/`;
  const person: Record<string, unknown> = {
    "@type": "Person",
    name: candidate.name,
    url,
  };
  const image = avatarSrc(candidate.image_url);
  if (image && isExternalUrl(image)) person.image = image;
  const party = politicalPartyName(candidate.party);
  if (party) person.affiliation = { "@type": "PoliticalParty", name: party };
  const sameAs = [
    candidate.website,
    ...Object.values(candidate.social_media ?? {}),
  ]
    .filter((link): link is string => isExternalUrl(link))
    .map((link) => link.trim());
  if (sameAs.length > 0) person.sameAs = [...new Set(sameAs)];
  const page: Record<string, unknown> = {
    "@type": "ProfilePage",
    "@id": url,
    url,
    name: candidate.name,
    isPartOf: SITE_ENTITY,
    mainEntity: person,
    breadcrumb: { "@id": `${url}#breadcrumb` },
  };
  if (race.updated_utc) page.dateModified = race.updated_utc;
  return {
    "@context": "https://schema.org",
    "@graph": [
      page,
      breadcrumbList(url, [
        ELECTIONS_CRUMB,
        { name: raceDisplayTitle(race), url: raceUrl },
        { name: candidate.name, url },
      ]),
    ],
  };
}

export const SITE_SHARE_IMAGE = `${SITE_ORIGIN}/og-image.png`;

/** Hosts that reliably serve a portrait to link-preview crawlers; others use the site image. */
function isKnownGoodHeadshot(url: string): boolean {
  try {
    const parsed = new URL(url);
    if (parsed.protocol !== "https:") return false;
    if (parsed.hostname === "s3.amazonaws.com")
      return parsed.pathname.startsWith("/ballotpedia-api");
    return [
      "upload.wikimedia.org",
      "bioguide.congress.gov",
      "www.congress.gov",
    ].includes(parsed.hostname);
  } catch {
    return false;
  }
}

/** og:image and twitter:card: a small headshot takes the "summary" card, the site image the large one. */
export function candidateShareImage(
  candidate: Pick<Candidate, "image_url"> | null | undefined,
): { image: string; card: "summary" | "summary_large_image" } {
  const headshot = avatarSrc(candidate?.image_url);
  if (headshot && isKnownGoodHeadshot(headshot))
    return { image: headshot, card: "summary" };
  return { image: SITE_SHARE_IMAGE, card: "summary_large_image" };
}

/** Serialise JSON-LD into a <script> tag that cannot be broken out of with "</script>". */
export function jsonLdScript(data: unknown): string {
  return `<script type="application/ld+json">${JSON.stringify(data).replace(
    /</g,
    "\\u003c",
  )}</script>`;
}

// Inline citations like "(https://a.gov/x; https://b.com/y)" or "Sources: …" are
// shown as links. This is a hand-written scanner because a regex here
// backtracked catastrophically; every step consumes input, so it stays linear.

/** Longest URL the scanner will read; anything longer is not a citation. */
const MAX_URL_LENGTH = 2048;
/** readUrl result for a run of MAX_URL_LENGTH characters with no terminator. */
const URL_TOO_LONG = -2;
/** Longest "Official campaign policy page:"-style label before a cited URL. */
const MAX_LABEL_LENGTH = 80;
/** Characters trimmed from the end of a URL: sentence punctuation, not path. */
const URL_TRAILING_PUNCTUATION = ".,:;!?'\"”’";
/** Unbracketed lead-ins for a citation list ("Sources: https://…"). */
const SOURCE_LEAD_IN =
  /\b(?:sources?(?: checked| urls?)?|official [a-z ]{0,40}?page)\s*:\s*(?=https?:\/\/)/gi;

function isSpace(ch: string | undefined): boolean {
  return ch !== undefined && (ch <= " " || ch === "\u00a0");
}

function isUrlStart(text: string, index: number): boolean {
  return (
    text.startsWith("https://", index) || text.startsWith("http://", index)
  );
}

/**
 * End index (exclusive) of the URL at `start`, -1 when unusable, or
 * URL_TOO_LONG. Commas and balanced parentheses belong to the URL.
 */
function readUrl(text: string, start: number): number {
  let parens = 0;
  let brackets = 0;
  let end = start;
  const limit = Math.min(text.length, start + MAX_URL_LENGTH);
  while (end < limit) {
    const ch = text[end];
    if (isSpace(ch) || ch === ";" || ch === "<" || ch === ">") break;
    if (ch === "(") parens += 1;
    else if (ch === ")") {
      if (parens === 0) break;
      parens -= 1;
    } else if (ch === "[") brackets += 1;
    else if (ch === "]") {
      if (brackets === 0) break;
      brackets -= 1;
    }
    end += 1;
  }
  if (end === limit && limit < text.length && !isSpace(text[end]))
    return URL_TOO_LONG;
  while (end > start && URL_TRAILING_PUNCTUATION.includes(text[end - 1]))
    end -= 1;
  // A URL must have something after the scheme.
  return /^https?:\/\/[^/]/.test(text.slice(start, end)) ? end : -1;
}

function skipSpaces(text: string, index: number): number {
  let i = index;
  while (isSpace(text[i])) i += 1;
  return i;
}

/** Index of the URL after an optional short "Label:" at `index`, or -1. */
function urlAfterLabel(text: string, index: number): number {
  if (isUrlStart(text, index)) return index;
  const limit = Math.min(text.length, index + MAX_LABEL_LENGTH);
  for (let i = index; i < limit; i += 1) {
    const ch = text[i];
    if (ch === ":") {
      if (i === index) return -1;
      const next = skipSpaces(text, i + 1);
      return isUrlStart(text, next) ? next : -1;
    }
    if (!/[\p{L}\p{N} '’-]/u.test(ch)) return -1;
  }
  return -1;
}

/** The URLs of a citation run at `index` ("url; label: url and url") and where it ends. */
function readUrlList(
  text: string,
  index: number,
  allowLabels: boolean,
): { urls: string[]; end: number } | typeof URL_TOO_LONG | null {
  const urls: string[] = [];
  const urlStart = allowLabels ? urlAfterLabel(text, index) : index;
  if (urlStart < 0 || !isUrlStart(text, urlStart)) return null;
  let end = readUrl(text, urlStart);
  if (end === URL_TOO_LONG) return URL_TOO_LONG;
  if (end < 0) return null;
  urls.push(text.slice(urlStart, end));
  for (;;) {
    let i = skipSpaces(text, end);
    let separated = false;
    if (text[i] === ";" || text[i] === ",") {
      i = skipSpaces(text, i + 1);
      separated = true;
    }
    if (/^and\s/i.test(text.slice(i, i + 4))) {
      i = skipSpaces(text, i + 3);
      separated = true;
    }
    // Whitespace alone may separate two bare URLs; a label needs a separator.
    const next = separated && allowLabels ? urlAfterLabel(text, i) : i;
    if (next < 0 || !isUrlStart(text, next)) break;
    const nextEnd = readUrl(text, next);
    if (nextEnd < 0) break;
    urls.push(text.slice(next, nextEnd));
    end = nextEnd;
  }
  return { urls, end };
}

interface Citations {
  /** The text with every citation removed (spacing not yet tidied). */
  prose: string;
  /** Cited URLs in order of appearance (may repeat). */
  urls: string[];
}

/** Remove inline source citations from prose and collect their URLs. */
function extractCitations(text: string): Citations {
  const urls: string[] = [];
  let prose = "";
  let copied = 0;
  // 1. Bracketed groups holding nothing but URLs. Brackets inside an over-long
  // URL are not retried, which would make "(http://(http://…" quadratic.
  let skipUntil = 0;
  for (let i = 0; i < text.length; i += 1) {
    const open = text[i];
    if (open !== "(" && open !== "[") continue;
    if (i < skipUntil) continue;
    const close = open === "(" ? ")" : "]";
    const list = readUrlList(text, skipSpaces(text, i + 1), true);
    if (list === URL_TOO_LONG) {
      skipUntil = i + MAX_URL_LENGTH;
      continue;
    }
    if (!list) continue;
    let end = skipSpaces(text, list.end);
    if (text[end] === ";" || text[end] === ",") end = skipSpaces(text, end + 1);
    if (text[end] !== close) continue;
    urls.push(...list.urls);
    prose += text.slice(copied, i);
    copied = end + 1;
    i = end;
  }
  prose += text.slice(copied);

  // 2. Unbracketed "Sources: https://… ; https://…" runs.
  let result = "";
  copied = 0;
  for (const match of prose.matchAll(SOURCE_LEAD_IN)) {
    const start = match.index ?? 0;
    if (start < copied) continue;
    const list = readUrlList(prose, start + match[0].length, true);
    if (!list || list === URL_TOO_LONG) continue;
    urls.push(...list.urls);
    result += prose.slice(copied, start);
    let end = list.end;
    // "…(n=550). Source: https://x . Next" — drop the orphaned period.
    const after = skipSpaces(prose, end);
    if (prose[after] === "." && /[.!?]\s*$/.test(result)) end = after + 1;
    copied = end;
  }
  result += prose.slice(copied);
  return { prose: result, urls };
}

/**
 * Undo JSON escapes that leaked into stored prose. A backslash-letter pair
 * needs other evidence of escaping, so a path like "C:\new" survives.
 */
export function unescapeLeakedJson(text: string): string {
  const evidence = /\\["']|\\u[0-9a-fA-F]{4}|\\n\\n|[.!?]\\[nrt]/.test(text);
  return text
    .replace(/\\u([0-9a-fA-F]{4})/g, (_, hex: string) =>
      String.fromCharCode(parseInt(hex, 16)),
    )
    .replace(/\\(["'])/g, "$1")
    .replace(/\\([nrt])/g, (escape: string, kind: string, offset: number) => {
      if (!evidence && /[\w:]/.test(text[offset - 1] ?? "")) return escape;
      return kind === "n" ? "\n" : " ";
    });
}

/** Tidy the spaces a removed citation leaves ("seat ." -> "seat."), sparing emoticons like ":)". */
export function tidySpacing(text: string): string {
  return text
    .replace(/[ \t\u00a0]{2,}/g, " ")
    .replace(/[ \t\u00a0]+([.,;:!?])(?=\s|$|["'”’])/g, "$1")
    .trim();
}

/** Prose for display: JSON escapes undone and URL-only citations removed. */
export function cleanDisplayText(text: string | null | undefined): string {
  if (typeof text !== "string") return "";
  return tidySpacing(extractCitations(unescapeLeakedJson(text)).prose);
}

export interface SourcedText {
  /** Readable paragraphs with inline URL citations removed. */
  paragraphs: string[];
  /** Cited URLs in first-seen order, deduplicated. */
  sources: { url: string; label: string }[];
}

/** Split a long cited paragraph into short ones plus a deduplicated source list. */
export function splitSourcedText(
  text: string | null | undefined,
  targetLength = 320,
): SourcedText {
  if (typeof text !== "string" || !text.trim())
    return { paragraphs: [], sources: [] };
  const { prose: raw, urls } = extractCitations(unescapeLeakedJson(text));
  const seen = new Set<string>();
  const sources: SourcedText["sources"] = [];
  for (const url of urls) {
    if (seen.has(url)) continue;
    seen.add(url);
    sources.push({ url, label: hostname(url, url) });
  }
  const prose = tidySpacing(raw);
  const blocks = prose
    .split(/\n\s*\n/)
    .map((block) => block.replace(/\s+/g, " ").trim())
    .filter(Boolean);

  const paragraphs: string[] = [];
  for (const block of blocks) {
    const local: string[] = [];
    let current = "";
    for (const sentence of splitSentences(block)) {
      current = current ? `${current} ${sentence}` : sentence;
      if (current.length >= targetLength) {
        local.push(current);
        current = "";
      }
    }
    if (current) {
      // A short tail reads better attached to the paragraph before it.
      if (local.length > 0 && current.length < targetLength / 3)
        local[local.length - 1] = `${local[local.length - 1]} ${current}`;
      else local.push(current);
    }
    paragraphs.push(...local);
  }
  return { paragraphs, sources };
}

/** Placeholder strings research data sometimes carries instead of a null. */
const PLACEHOLDER_TEXT = new Set(["null", "none", "undefined", "n/a"]);

/** "Office · District · Jurisdiction", dropping a part another part already contains. */
export function raceLocationLabel(
  race: Pick<Race, "office" | "district" | "jurisdiction"> &
    Partial<Pick<Race, "id" | "state" | "election_date">>,
): string {
  // Senate "districts" are free research text ("Statewide (Class 1 seat)",
  // sometimes wrong); the seat class comes from a fixed table instead.
  const isSenate = classifyOffice(race.office) === "senate";
  const district = isSenate
    ? race.id
      ? senateSeatLabel({ ...race, id: race.id })
      : null
    : race.district;
  const parts = [race.office, district, race.jurisdiction]
    .map((part) => (part ?? "").trim())
    .filter((part) => part && !PLACEHOLDER_TEXT.has(part.toLowerCase()));
  const kept = parts.filter((part, index) => {
    const lower = part.toLowerCase();
    return !parts.some((other, otherIndex) => {
      if (otherIndex === index) return false;
      const otherLower = other.toLowerCase();
      if (otherLower === lower) return otherIndex < index;
      return otherLower.includes(lower);
    });
  });
  return kept.join(" · ");
}

/** The race as the race page embeds it: everything shown, minus pipeline internals. */
export function raceDetailPayload(race: Race): Race {
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  const { pipeline_state, run_audit, agent_metrics, ...rest } = race;
  return rest as Race;
}

/** What a candidate page embeds: the race header and that one candidate in full. */
export function candidatePagePayload(race: Race, slug: string): Race {
  const { candidate } = resolveCandidate(race, slug);
  const {
    description,
    polling,
    polling_note,
    forecast,
    reviews,
    validation_grade,
    ...header
  } = raceDetailPayload(race);
  void description;
  void polling;
  void polling_note;
  void forecast;
  void reviews;
  void validation_grade;
  return {
    ...header,
    polling: [],
    reviews: [],
    candidates: (race.candidates ?? []).map((entry) =>
      entry === candidate
        ? entry
        : ({
            name: entry.name,
            party: entry.party,
            incumbent: entry.incumbent,
            image_url: entry.image_url,
            withdrawn: entry.withdrawn,
          } as Candidate),
    ),
  } as Race;
}

/** What the compare page embeds: no race overview, polls or reviews. */
export function comparePagePayload(race: Race): Race {
  const base = raceDetailPayload(race);
  return {
    id: base.id,
    schema_version: base.schema_version,
    title: base.title,
    office: base.office,
    state: base.state,
    jurisdiction: base.jurisdiction,
    district: base.district,
    election_date: base.election_date,
    updated_utc: base.updated_utc,
    contest_stage: base.contest_stage,
    generator: [],
    polling: [],
    reviews: [],
    validation_grade: base.validation_grade,
    forecast: base.forecast
      ? ({
          rating: base.forecast.rating,
          predicted_winner_name: base.forecast.predicted_winner_name,
          predicted_winner_party: base.forecast.predicted_winner_party,
          win_probability: base.forecast.win_probability,
          party_probabilities: base.forecast.party_probabilities,
        } as RaceForecast)
      : undefined,
    candidates: (base.candidates ?? []).map(
      (candidate) =>
        ({
          name: candidate.name,
          party: candidate.party,
          incumbent: candidate.incumbent,
          withdrawn: candidate.withdrawn,
          image_url: candidate.image_url,
          website: candidate.website,
          summary: candidate.summary,
          issues: candidate.issues,
          career_history: candidate.career_history,
          education: candidate.education,
          donor_summary: candidate.donor_summary,
          donor_source_url: candidate.donor_source_url,
          voting_summary: candidate.voting_summary,
          voting_source_url: candidate.voting_source_url,
        }) as Candidate,
    ),
  } as Race;
}
