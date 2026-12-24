/** What a profile page sends to the browser, and its head metadata. */
import type {
  Candidate,
  CanonicalIssue,
  CareerEntry,
  EducationEntry,
  IssueKey,
  IssueStance,
  Race,
  Source,
} from "$lib/types";
import type { Official, OfficialSource } from "./types";
import type { Jurisdiction, StateOfficial } from "./state-types";
import type { OfficeElection } from "./elections";
import type {
  OfficialAction,
  OfficialResearchDocument,
} from "./research-types";
import type { Colleagues, PlaceLink } from "./pages";
import {
  entryNote,
  formatOfficialDate,
  hasTermEnded,
  servicePeriods,
} from "./terms";
import {
  officeLabel,
  officeTitle,
  officialStateName,
  seatCode,
  seatPlace,
} from "./labels";
import { OFFICE_DESCRIPTIONS, placeInState, stateOfficeLabel } from "./offices";
import { OFFICIALS_PATH, officialPath, placePath, statePath } from "./paths";
import { parseName } from "./research";
import { avatarSrc } from "$lib/utils/avatar";
import {
  politicalPartyName,
  resolveCandidate,
  SITE_ORIGIN,
} from "$lib/utils/racePage";
import {
  DESCRIPTION_LIMIT,
  TITLE_LIMIT,
  raceDisplayTitle,
} from "$lib/utils/raceTitle";
import { raceElectionYear } from "$lib/utils/archive";
import { isExternalUrl } from "$lib/utils/url";

// ---------------------------------------------------------------------------
// The person
// ---------------------------------------------------------------------------

export interface ProfilePeriod {
  label: string;
  party: string | null;
  start: string;
  end: string | null;
  terms: number;
}

/**
 * One shape for every level, from the President to a justice of the peace.
 * A null fact is one our sources do not publish.
 */
export interface OfficialView {
  slug: string;
  name: string;
  first_name: string;
  last_name: string;
  image_url: string | null;
  /** "U.S. Representative", "Justice of the Peace". */
  title: string;
  /** "Georgia's 5th District", "District 5, Benton County, Arkansas". */
  area: string | null;
  /** Title and area in one line. */
  office: string;
  /** "GA-5"; empty when the seat has no short code. */
  code: string;
  description: string | null;
  /** Pages above this one, after "Officials". */
  parents: PlaceLink[];
  party: string | null;
  caucus: string | null;
  nonpartisan: boolean;
  in_office_since: string | null;
  term_start: string | null;
  term_end: string | null;
  term_end_basis: "source" | "law" | null;
  /** Set only when they were not elected to this term. */
  entry_note: string | null;
  non_voting: boolean;
  website: string | null;
  contact_url: string | null;
  email: string | null;
  phone: string | null;
  address: string | null;
  confidence: StateOfficial["confidence"] | null;
  history: ProfilePeriod[];
  links: OfficialSource[];
  sources: OfficialSource[];
  /** Term limits and election cycle; null when we have no rule for the office. */
  election: OfficeElection | null;
}

const FEDERAL_DESCRIPTIONS: Record<Official["office"], string> = {
  president:
    "Heads the federal government's executive branch and commands the armed forces.",
  vice_president:
    "First in line to the presidency; presides over the U.S. Senate and breaks tied votes.",
  us_senate:
    "Votes on federal laws, treaties and the President's nominees. Each state has two senators.",
  us_house:
    "Votes on federal laws and spending for one congressional district.",
  governor: "Heads the state's executive branch and signs or vetoes its laws.",
};

export function federalView(
  official: Official,
  election: OfficeElection | null = null,
): OfficialView {
  const stateName = officialStateName(official.state);
  return {
    slug: official.slug,
    name: official.name,
    first_name: official.first_name,
    last_name: official.last_name,
    image_url: official.image_url,
    title: officeTitle(official),
    area: seatPlace(official),
    office: officeLabel(official),
    code: seatCode(official),
    // Delegates and territorial governors do not fit the general description.
    description:
      official.non_voting ||
      (official.office === "governor" && isTerritory(official.state))
        ? null
        : FEDERAL_DESCRIPTIONS[official.office],
    parents:
      official.state && stateName
        ? [{ name: stateName, href: statePath(official.state) }]
        : [],
    party: official.party,
    caucus: official.caucus,
    nonpartisan: false,
    in_office_since: official.in_office_since,
    term_start: official.term_start,
    term_end: official.term_end,
    term_end_basis: official.term_end ? "source" : null,
    entry_note: entryNote(official),
    non_voting: official.non_voting,
    website: official.website,
    contact_url: official.contact_url,
    email: null,
    phone: official.phone,
    address: official.address,
    confidence: null,
    history: servicePeriods(official.terms).map((period) => ({
      label: officeLabel(period),
      party: period.party,
      start: period.start,
      end: period.end,
      terms: period.terms,
    })),
    links: official.links,
    sources: official.sources,
    election,
  };
}

function isTerritory(code: string | null): boolean {
  return ["AS", "GU", "MP", "PR", "VI"].includes(code ?? "");
}

/** `ownPage`: the place has a page of its own to link to. */
export function stateOfficialView(
  official: StateOfficial,
  state: string,
  place: Jurisdiction | undefined,
  ownPage: boolean,
  election: OfficeElection | null = null,
): OfficialView {
  const parents: PlaceLink[] = [
    { name: officialStateName(state) ?? state, href: statePath(state) },
  ];
  if (place && ownPage)
    parents.push({ name: place.name, href: placePath(state, place.slug) });
  return {
    slug: official.slug,
    name: official.name,
    first_name: official.first_name,
    last_name: official.last_name,
    image_url: official.image_url,
    title: official.title,
    area: [official.seat, placeInState(place, state)]
      .filter(Boolean)
      .join(", "),
    office: stateOfficeLabel(official, place, state),
    code: "",
    description: OFFICE_DESCRIPTIONS[official.office],
    parents,
    party: official.party,
    caucus: null,
    nonpartisan: official.nonpartisan === true,
    in_office_since: official.in_office_since,
    term_start: official.term_start,
    term_end: official.term_end,
    term_end_basis: official.term_end_basis,
    entry_note:
      official.elected === false ? "Appointed to the current term" : null,
    non_voting: false,
    website: official.website,
    contact_url: official.contact_url,
    email: official.email,
    phone: official.phone,
    address: official.address,
    confidence: official.confidence,
    history: [],
    links: official.links,
    sources: official.sources,
    election,
  };
}

// ---------------------------------------------------------------------------
// Research
// ---------------------------------------------------------------------------

/** Research on an official, from either of its two homes. */
export interface OfficialResearch {
  origin:
    | {
        /** Written about them in office. */
        kind: "office";
        officeLabel: string;
      }
    | {
        /** Written about them as a candidate, in a published race file. */
        kind: "race";
        raceId: string;
        raceTitle: string;
        /** Election year the research was written for. */
        year: number | null;
        /** Full candidate page. */
        href: string;
      };
  updatedUtc: string;
  summary: string;
  summary_sources: Source[];
  issues: Partial<Record<IssueKey, IssueStance>>;
  notApplicable: CanonicalIssue[];
  actions: OfficialAction[];
  /** Prose account of what they did in office. */
  record: string | null;
  record_sources: Source[];
  career: CareerEntry[];
  education: EducationEntry[];
}

/**
 * - `found`: research to show.
 * - `none`: no published research matches.
 * - `unavailable`: a match may exist but the data could not be read, which must
 *   never be shown as "not researched".
 */
export type OfficialResearchState =
  | { status: "found"; research: OfficialResearch }
  | { status: "none" }
  | { status: "unavailable"; href: string | null };

export interface OfficialPageData {
  official: OfficialView;
  asOf: string;
  /** Build date; the browser replaces it with the real one on hydration. */
  today: string;
  research: OfficialResearchState;
  colleagues: Colleagues | null;
  /** False for a local profile with nothing beyond its directory entry. */
  indexable: boolean;
}

/** Only the matched candidate's research, or null if not in the file. */
export function officialResearchPayload(
  race: Race,
  slug: string,
): OfficialResearch | null {
  const { candidate } = resolveCandidate(race, slug) as {
    candidate: Candidate | null | undefined;
  };
  if (!candidate) return null;
  return {
    origin: {
      kind: "race",
      raceId: race.id,
      raceTitle: raceDisplayTitle(race),
      year: raceElectionYear(race),
      href: `/races/${race.id}/${slug}/`,
    },
    updatedUtc: race.updated_utc,
    summary: candidate.summary,
    summary_sources: candidate.summary_sources ?? [],
    issues: candidate.issues,
    notApplicable: [],
    actions: [],
    record: candidate.voting_summary ?? null,
    record_sources: candidate.voting_sources ?? [],
    career: candidate.career_history ?? [],
    education: candidate.education ?? [],
  };
}

const wordKey = (name: string) => {
  const { tokens, suffix } = parseName(name);
  return `${tokens.join(" ")}|${suffix ?? ""}`;
};

/**
 * True when the document is about this person: the slug matches and its name is
 * one the official goes by, word for word. A slug can be reused when an office
 * changes hands, and one person's positions must never appear on another's page.
 */
export function researchIsAbout(
  doc: Pick<OfficialResearchDocument, "slug" | "name">,
  official: Pick<
    Official,
    "slug" | "name" | "first_name" | "last_name" | "aliases"
  >,
): boolean {
  if (doc.slug !== official.slug || !doc.name?.trim()) return false;
  const wanted = wordKey(doc.name);
  return [
    official.name,
    `${official.first_name} ${official.last_name}`,
    ...official.aliases,
  ].some((name) => wordKey(name) === wanted);
}

export function documentResearch(
  doc: OfficialResearchDocument,
): OfficialResearch {
  return {
    origin: { kind: "office", officeLabel: doc.office_label },
    updatedUtc: doc.updated_utc,
    summary: doc.summary,
    summary_sources: doc.summary_sources,
    issues: doc.issues,
    notApplicable: doc.issues_not_applicable,
    actions: [...doc.actions].sort((a, b) =>
      (b.date ?? "").localeCompare(a.date ?? ""),
    ),
    record: null,
    record_sources: [],
    career: [],
    education: [],
  };
}

// ---------------------------------------------------------------------------
// Head metadata
// ---------------------------------------------------------------------------

const SITE_SUFFIX = " | Smarter.Vote";

/** "Jane Doe, U.S. Representative (GA-5) | Smarter.Vote", shortened to fit. */
export function officialPageTitle(official: OfficialView): string {
  const { name, code } = official;
  const title = official.title.replace(" of the United States", "");
  const place = official.parents.at(-1)?.name;
  const options = [
    code
      ? `${name}, ${title} (${code})`
      : place
        ? `${name}, ${title}, ${place}`
        : `${name}, ${title}`,
    code ? `${name} (${code})` : `${name}, ${title}`,
    name,
  ].map((text) => `${text}${SITE_SUFFIX}`);
  return options.find((text) => text.length <= TITLE_LIMIT) ?? options.at(-1)!;
}

/** Dated, so a search result still reads true after the term is over. */
export function officialMetaDescription(
  official: Pick<OfficialView, "name" | "office">,
  asOf: string,
): string {
  const lead = `${official.name}: ${official.office}, as of ${formatOfficialDate(asOf)}.`;
  const detail = " Term dates, contact details, positions and sources.";
  return lead.length + detail.length <= DESCRIPTION_LIMIT
    ? `${lead}${detail}`
    : lead;
}

export function officialCanonicalUrl(slug: string): string {
  return `${SITE_ORIGIN}${officialPath(slug)}`;
}

/** Officials › parents › name, as schema.org markup. */
export function breadcrumbJsonLd(
  url: string,
  name: string,
  parents: readonly PlaceLink[],
): Record<string, unknown> {
  return {
    "@type": "BreadcrumbList",
    "@id": `${url}#breadcrumb`,
    itemListElement: [
      { name: "Elected officials", item: `${SITE_ORIGIN}${OFFICIALS_PATH}` },
      ...parents.map((parent) => ({
        name: parent.name,
        item: `${SITE_ORIGIN}${parent.href}`,
      })),
      { name, item: url },
    ].map((entry, i) => ({ "@type": "ListItem", position: i + 1, ...entry })),
  };
}

/**
 * schema.org JSON-LD: a ProfilePage about the official (Person) with its
 * breadcrumb. The job title is left out once the term is over.
 */
export function officialJsonLd(
  official: OfficialView,
  asOf: string,
  today: string,
): Record<string, unknown> {
  const url = officialCanonicalUrl(official.slug);
  const person: Record<string, unknown> = {
    "@type": "Person",
    name: official.name,
    givenName: official.first_name,
    familyName: official.last_name,
    url,
  };
  if (!hasTermEnded(official.term_end, today))
    person.jobTitle = official.office;
  const image = avatarSrc(official.image_url);
  if (image) person.image = image;
  const party = politicalPartyName(official.party);
  if (party) person.affiliation = { "@type": "PoliticalParty", name: party };
  const sameAs = [official.website, ...official.links.map((link) => link.url)]
    .filter((link): link is string => isExternalUrl(link))
    .map((link) => link.trim());
  if (sameAs.length > 0) person.sameAs = [...new Set(sameAs)];
  return {
    "@context": "https://schema.org",
    "@graph": [
      {
        "@type": "ProfilePage",
        "@id": url,
        url,
        name: official.name,
        isPartOf: {
          "@type": "WebSite",
          name: "Smarter.Vote",
          url: `${SITE_ORIGIN}/`,
        },
        dateModified: asOf,
        mainEntity: person,
        breadcrumb: { "@id": `${url}#breadcrumb` },
      },
      breadcrumbJsonLd(url, official.name, official.parents),
    ],
  };
}
