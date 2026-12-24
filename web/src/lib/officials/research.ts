/**
 * Match sitting officials to the campaign research we published.
 *
 * A wrong match puts one person's positions on another person's page, so every
 * rule here fails closed: anything short of a clear, single match is null.
 *
 * 1. Seat rule: the candidate is flagged as the incumbent in a race for the
 *    official's own seat, and the surname and given name (or a common short
 *    form of it) agree.
 * 2. Name rule, for people running for another office or in a redrawn
 *    district: the full name and the party agree, and nobody else of that
 *    party running in the state has a name that could be theirs.
 *
 * `Candidate.incumbent` can be wrong and says nothing about who won, so it is
 * only ever used together with a name.
 */
import type { CandidateSummary, RaceSummary } from "$lib/types";
import type { Official, OfficialOffice } from "./types";
import { officialStateName } from "./labels";
import { candidateSlug } from "$lib/utils/format";
import { partyKey } from "$lib/utils/party";
import { canonicalRaceState } from "$lib/utils/states";

export interface OfficialResearchMatch {
  raceId: string;
  candidateSlug: string;
}

export type OfficialMatchRule = "seat" | "name";

export type OfficialIdentity = Pick<
  Official,
  | "slug"
  | "name"
  | "first_name"
  | "last_name"
  | "aliases"
  | "party"
  | "office"
  | "state"
  | "district"
>;

type RaceCandidate = Pick<CandidateSummary, "name" | "party" | "incumbent">;

// ---------------------------------------------------------------------------
// Names
// ---------------------------------------------------------------------------

const SUFFIXES: Readonly<Record<string, string>> = {
  jr: "jr",
  junior: "jr",
  sr: "sr",
  senior: "sr",
  ii: "ii",
  iii: "iii",
  iv: "iv",
};

/**
 * Given names and their common short forms, for the seat rule only. Mirrors
 * the unambiguous part of shared/name_variants.py: a wrong link here still
 * needs the same surname, the same seat and the incumbent flag.
 */
const GIVEN_NAME_GROUPS: readonly (readonly string[])[] = [
  ["abigail", "abby"],
  ["alexander", "alex"],
  ["andrew", "andy", "drew"],
  ["anthony", "tony"],
  ["benjamin", "ben"],
  ["bradley", "brad"],
  ["catherine", "katherine", "kathryn", "cathy", "kathy", "kate", "katie"],
  ["charles", "charlie", "chuck"],
  ["christopher", "chris"],
  ["clayton", "clay"],
  ["christine", "christina", "chris"],
  ["daniel", "dan", "danny"],
  ["david", "dave"],
  ["deborah", "debra", "debbie", "deb"],
  ["donald", "don"],
  ["douglas", "doug"],
  ["edward", "ed", "eddie"],
  ["elizabeth", "liz", "beth", "betsy"],
  ["gabriel", "gabe"],
  ["gerald", "jerry"],
  ["gilbert", "gil"],
  ["gregory", "greg"],
  ["henry", "hank"],
  ["jacob", "jake"],
  ["james", "jim", "jimmy"],
  ["jefferson", "jeff"],
  ["jeffrey", "jeff"],
  ["jennifer", "jen", "jenny"],
  ["john", "johnny", "jack"],
  ["jonathan", "jon"],
  ["joseph", "joe", "joey"],
  ["joshua", "josh"],
  ["kenneth", "ken"],
  ["kimberly", "kim"],
  ["lawrence", "larry"],
  ["louis", "luis", "lou"],
  ["margaret", "maggie", "meg"],
  ["matthew", "matt"],
  ["michael", "mike"],
  ["nathaniel", "nathan", "nate"],
  ["nicholas", "nick"],
  ["patrick", "pat"],
  ["patricia", "pat", "patty"],
  ["peter", "pete"],
  ["philip", "phillip", "phil"],
  ["raymond", "ray"],
  ["rebecca", "becky", "becca"],
  ["richard", "rich", "rick", "dick"],
  ["robert", "rob", "bob", "bobby"],
  ["ronald", "ron", "ronnie"],
  ["samuel", "sam"],
  ["stephen", "steven", "steve"],
  ["susan", "sue", "susie"],
  ["theodore", "ted"],
  ["thomas", "tom", "tommy"],
  ["timothy", "tim"],
  ["victoria", "vicky", "vicki"],
  ["william", "will", "bill", "billy"],
  ["zachary", "zach", "zack"],
];

function sameGivenName(a: string, b: string): boolean {
  return (
    a === b ||
    GIVEN_NAME_GROUPS.some((group) => group.includes(a) && group.includes(b))
  );
}

interface ParsedName {
  /** Name words in order, folded to a–z, without suffix or quoted nickname. */
  tokens: string[];
  suffix: string | null;
  /** Quoted or bracketed nicknames: Robert C. "Bobby" Scott -> ["bobby"]. */
  nicknames: string[];
}

function words(value: string): string[] {
  // candidateSlug folds accents, case and punctuation the way page URLs do.
  // Apostrophes join ("O'Leary" -> "oleary"); everything else separates.
  const joined = value.replace(/['’‘`]/g, "").trim();
  return joined ? candidateSlug(joined).split("-").filter(Boolean) : [];
}

export function parseName(name: string): ParsedName {
  const nicknames: string[] = [];
  const bare = name.replace(
    /["“”]([^"“”]+)["“”]|\(([^)]+)\)/g,
    (_, quoted?: string, bracketed?: string) => {
      const nickname = words(quoted ?? bracketed ?? "").join(" ");
      if (nickname) nicknames.push(nickname);
      return " ";
    },
  );
  const tokens = words(bare);
  let suffix: string | null = null;
  while (tokens.length > 2 && SUFFIXES[tokens[tokens.length - 1]])
    suffix = SUFFIXES[tokens.pop()!];
  return { tokens, suffix, nicknames };
}

function endsWith(tokens: string[], ending: string[]): boolean {
  return (
    ending.length > 0 &&
    tokens.length > ending.length &&
    ending.every(
      (token, i) => tokens[tokens.length - ending.length + i] === token,
    )
  );
}

/**
 * Both give middle names and they disagree ("John A. Smith", "John B. Smith").
 * An initial agrees with a full name that starts with it.
 */
function middlesConflict(a: string[], b: string[]): boolean {
  if (a.length === 0 || b.length === 0) return false;
  return !a.some((x) =>
    b.some((y) => (x.length === 1 || y.length === 1 ? x[0] === y[0] : x === y)),
  );
}

interface OfficialNames {
  surname: string[];
  /** The official's name and aliases, each parsed. */
  forms: ParsedName[];
  suffixes: Set<string>;
}

const namesCache = new WeakMap<OfficialIdentity, OfficialNames>();

function officialNames(official: OfficialIdentity): OfficialNames {
  const cached = namesCache.get(official);
  if (cached) return cached;
  const forms = [
    official.name,
    `${official.first_name} ${official.last_name}`,
    ...official.aliases,
  ].map(parseName);
  const names: OfficialNames = {
    surname: parseName(`x x ${official.last_name}`).tokens.slice(2),
    forms,
    suffixes: new Set(
      forms.flatMap((form) => (form.suffix ? [form.suffix] : [])),
    ),
  };
  namesCache.set(official, names);
  return names;
}

/** The same name word for word, ignoring single-letter initials. */
function sameWords(a: ParsedName, b: ParsedName): boolean {
  const text = (parsed: ParsedName) =>
    parsed.tokens.filter((token) => token.length > 1).join(" ");
  return a.tokens.length > 1 && text(a) === text(b);
}

function givenNames(parsed: ParsedName, surname: string[]): string[] {
  return parsed.tokens.slice(0, parsed.tokens.length - surname.length);
}

/**
 * Seat-rule name test: same surname, and the first given name (or a quoted
 * nickname) agrees with one the official uses, allowing common short forms.
 */
function namesAgree(official: OfficialIdentity, candidate: string): boolean {
  const { surname, forms, suffixes } = officialNames(official);
  const parsed = parseName(candidate);
  // Both name a generation and disagree: a parent and child, not one person.
  if (
    parsed.suffix !== null &&
    suffixes.size > 0 &&
    !suffixes.has(parsed.suffix)
  )
    return false;
  // Covers a surname the file gives in a longer form ("Darline Graham" for
  // Darline Graham Nordone).
  if (forms.some((form) => sameWords(form, parsed))) return true;
  if (!endsWith(parsed.tokens, surname)) return false;

  const given = givenNames(parsed, surname);
  // A leading initial ("J. French Hill") is not a name to match on.
  const candidateGiven = [
    given.find((token) => token.length > 1),
    ...parsed.nicknames.map((nickname) => nickname.split(" ")[0]),
  ].filter((token): token is string => !!token);

  return forms.some((form) => {
    if (!endsWith(form.tokens, surname)) return false;
    const formGiven = givenNames(form, surname);
    const officialGiven = [
      formGiven.find((token) => token.length > 1),
      ...form.nicknames.map((nickname) => nickname.split(" ")[0]),
    ].filter((token): token is string => !!token);
    return officialGiven.some((a) =>
      candidateGiven.some((b) => sameGivenName(a, b)),
    );
  });
}

/**
 * Name-rule test: the whole name is one the official goes by. Middle names may
 * be missing on one side but not contradict, and a generational suffix must be
 * present on both sides or neither (a "Jr." may be the official's child).
 */
function fullNamesAgree(
  official: OfficialIdentity,
  candidate: string,
): boolean {
  const { surname, forms, suffixes } = officialNames(official);
  const parsed = parseName(candidate);
  if (!endsWith(parsed.tokens, surname)) return false;
  if (parsed.suffix ? !suffixes.has(parsed.suffix) : suffixes.size > 0)
    return false;

  const [first, ...middle] = givenNames(parsed, surname);
  const firsts = [first, ...parsed.nicknames];
  const officialMiddles = forms
    .filter((form) => endsWith(form.tokens, surname))
    .map((form) => givenNames(form, surname).slice(1))
    .filter((names) => names.length > 0);
  if (
    officialMiddles.length > 0 &&
    officialMiddles.every((names) => middlesConflict(names, middle))
  )
    return false;

  return forms.some((form) => {
    if (!endsWith(form.tokens, surname)) return false;
    const [formFirst] = givenNames(form, surname);
    return [formFirst, ...form.nicknames].some(
      (a) => a.length > 1 && firsts.includes(a),
    );
  });
}

// ---------------------------------------------------------------------------
// Seats and parties
// ---------------------------------------------------------------------------

interface RaceSeat {
  office: OfficialOffice;
  state: string;
  /** House district, 0 for at-large. */
  district: number | null;
}

const seatCache = new WeakMap<RaceSummary, RaceSeat | null>();

/** The seat a race is for, from its id ("ga-house-05-2026", "az-01-house-2026"). */
export function raceSeat(race: RaceSummary): RaceSeat | null {
  let seat = seatCache.get(race);
  if (seat === undefined) {
    seat = parseRaceSeat(race);
    seatCache.set(race, seat);
  }
  return seat;
}

function parseRaceSeat(race: RaceSummary): RaceSeat | null {
  const state = canonicalRaceState(race);
  if (!state) return null;
  const parts = race.id.toLowerCase().split("-");
  if (parts.includes("senate"))
    return { office: "us_senate", state, district: null };
  if (parts.includes("governor"))
    return { office: "governor", state, district: null };
  if (!parts.includes("house")) return null;
  const district = parts.find((part) => /^\d{1,2}$/.test(part));
  return {
    office: "us_house",
    state,
    district: district ? Number(district) : 0,
  };
}

function sameSeat(official: OfficialIdentity, seat: RaceSeat): boolean {
  return (
    official.office === seat.office &&
    officialStateName(official.state) === seat.state &&
    (seat.office !== "us_house" || official.district === seat.district)
  );
}

function sameParty(
  a: string | null | undefined,
  b: string | null | undefined,
): boolean {
  if (!a?.trim() || !b?.trim()) return false;
  const key = partyKey(a);
  if (key !== partyKey(b)) return false;
  return key !== "other" || a.trim().toLowerCase() === b.trim().toLowerCase();
}

function seatRule(
  official: OfficialIdentity,
  seat: RaceSeat,
  candidate: RaceCandidate,
): boolean {
  return (
    candidate.incumbent === true &&
    sameSeat(official, seat) &&
    namesAgree(official, candidate.name)
  );
}

function nameRule(
  official: OfficialIdentity,
  seat: RaceSeat,
  candidate: RaceCandidate,
): boolean {
  return (
    officialStateName(official.state) === seat.state &&
    // Flagged as holding an office this official does not hold: someone else.
    !(candidate.incumbent && seat.office !== official.office) &&
    sameParty(official.party, candidate.party) &&
    fullNamesAgree(official, candidate.name)
  );
}

/** Same party and a name that could be the official's, in any contest. */
function possibleNamesake(
  official: OfficialIdentity,
  _seat: RaceSeat,
  candidate: RaceCandidate,
): boolean {
  return (
    sameParty(official.party, candidate.party) &&
    namesAgree(official, candidate.name)
  );
}

// ---------------------------------------------------------------------------
// Matching
// ---------------------------------------------------------------------------

interface Hit {
  race: RaceSummary;
  candidate: RaceCandidate;
}

function findHits(
  official: OfficialIdentity,
  summaries: readonly RaceSummary[],
  rule: typeof seatRule,
): Hit[] {
  const state = officialStateName(official.state);
  const hits: Hit[] = [];
  for (const race of summaries) {
    const seat = raceSeat(race);
    if (!seat || seat.state !== state) continue;
    for (const candidate of race.candidates ?? [])
      if (rule(official, seat, candidate)) hits.push({ race, candidate });
  }
  return hits;
}

/**
 * The matching race and candidate plus the rule that found it, or null.
 * `officials` lets the name rule also refuse when two officials in the state
 * would claim the same candidate; pass it whenever it is at hand.
 */
export function explainOfficialMatch(
  official: OfficialIdentity,
  summaries: readonly RaceSummary[],
  officials: readonly OfficialIdentity[] = [],
): (OfficialResearchMatch & { rule: OfficialMatchRule }) | null {
  // President and Vice President have no state, so no state contest can match.
  if (!official.state) return null;

  const bySeat = findHits(official, summaries, seatRule);
  if (bySeat.length > 1) return null;
  const rule: OfficialMatchRule = bySeat.length === 1 ? "seat" : "name";
  const hits =
    bySeat.length === 1 ? bySeat : findHits(official, summaries, nameRule);
  if (hits.length !== 1) return null;

  const [{ race, candidate }] = hits;
  if (rule === "name") {
    // Anyone else in the state who could be this person under the wider seat
    // test makes the match a guess. Alaska's 2026 Senate race really had both
    // the senator, as "Daniel S. Sullivan", and a "Dan J. Sullivan".
    if (findHits(official, summaries, possibleNamesake).length > 1) return null;
    const seat = raceSeat(race)!;
    const contested = officials.some(
      (other) =>
        other.slug !== official.slug &&
        (seatRule(other, seat, candidate) || nameRule(other, seat, candidate)),
    );
    if (contested) return null;
  }
  // Two people in one race whose names share a slug cannot be told apart by URL.
  const slug = candidateSlug(candidate.name);
  if (race.candidates.filter((c) => candidateSlug(c.name) === slug).length > 1)
    return null;
  return { raceId: race.id, candidateSlug: slug, rule };
}

/** The race and candidate page holding our research on `official`, or null. */
export function matchOfficialResearch(
  official: OfficialIdentity,
  summaries: readonly RaceSummary[],
  officials: readonly OfficialIdentity[] = [],
): OfficialResearchMatch | null {
  const match = explainOfficialMatch(official, summaries, officials);
  return match && { raceId: match.raceId, candidateSlug: match.candidateSlug };
}

/**
 * Slug of the sitting official a candidate is, or null: the exact inverse of
 * {@link matchOfficialResearch}. The name rule has to know the pairing is
 * unique in the state, so it only applies when `summaries` (every published
 * race, or at least every race in that state) is passed; without it only the
 * seat rule can match.
 */
export function matchCandidateToOfficial(
  raceSummary: RaceSummary,
  candidate: RaceCandidate,
  officials: readonly OfficialIdentity[],
  summaries?: readonly RaceSummary[],
): string | null {
  const seat = raceSeat(raceSummary);
  if (!seat) return null;
  const slug = candidateSlug(candidate.name);
  const matches = officials.filter((official) => {
    // Cheap test first: most officials are in another state.
    if (officialStateName(official.state) !== seat.state) return false;
    const match = explainOfficialMatch(
      official,
      summaries ?? [raceSummary],
      officials,
    );
    return (
      match !== null &&
      match.raceId === raceSummary.id &&
      match.candidateSlug === slug &&
      (match.rule === "seat" || summaries !== undefined)
    );
  });
  return matches.length === 1 ? matches[0].slug : null;
}
