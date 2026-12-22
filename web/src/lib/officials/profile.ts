/** What a profile page sends to the browser, and its head metadata. */
import type { Candidate, Race } from "$lib/types";
import type { Official } from "./types";
import { formatOfficialDate, hasTermEnded } from "./terms";
import { officeLabel, officeTitle, seatCode } from "./labels";
import { OFFICIALS_PATH, officialPath } from "./paths";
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

/** The slice of a published race file an official's page shows. */
export interface OfficialResearch {
  raceId: string;
  raceTitle: string;
  /** Election year the research was written for. */
  year: number | null;
  updatedUtc: string;
  /** Full candidate page. */
  href: string;
  candidate: Pick<Candidate, "name" | "summary" | "summary_sources" | "issues">;
}

/**
 * - `found`: we researched this person as a candidate.
 * - `none`: no published research matches.
 * - `unavailable`: a match may exist but the data could not be read, which must
 *   never be shown as "not researched".
 */
export type OfficialResearchState =
  | { status: "found"; research: OfficialResearch }
  | { status: "none" }
  | { status: "unavailable"; href: string | null };

export interface OfficialPageData {
  official: Official;
  asOf: string;
  /** Build date; the browser replaces it with the real one on hydration. */
  today: string;
  research: OfficialResearchState;
}

/** Only the matched candidate's summary and issues, or null if not in the file. */
export function officialResearchPayload(
  race: Race,
  slug: string,
): OfficialResearch | null {
  const { candidate } = resolveCandidate(race, slug);
  if (!candidate) return null;
  return {
    raceId: race.id,
    raceTitle: raceDisplayTitle(race),
    year: raceElectionYear(race),
    updatedUtc: race.updated_utc,
    href: `/races/${race.id}/${slug}/`,
    candidate: {
      name: candidate.name,
      summary: candidate.summary,
      summary_sources: candidate.summary_sources,
      issues: candidate.issues,
    },
  };
}

const SITE_SUFFIX = " | Smarter.Vote";

/** "Jane Doe, U.S. Representative (GA-5) | Smarter.Vote", shortened to fit. */
export function officialPageTitle(official: Official): string {
  const code = seatCode(official);
  const title = officeTitle(official).replace(" of the United States", "");
  const options = [
    `${official.name}, ${title}${code ? ` (${code})` : ""}`,
    code ? `${official.name} (${code})` : official.name,
    official.name,
  ].map((text) => `${text}${SITE_SUFFIX}`);
  return options.find((text) => text.length <= TITLE_LIMIT) ?? options.at(-1)!;
}

/** Dated, so a search result still reads true after the term is over. */
export function officialMetaDescription(
  official: Official,
  asOf: string,
): string {
  const lead = `${official.name}: ${officeLabel(official)}, as of ${formatOfficialDate(asOf)}.`;
  const detail = " Term dates, contact details, service history and sources.";
  return lead.length + detail.length <= DESCRIPTION_LIMIT
    ? `${lead}${detail}`
    : lead;
}

export function officialCanonicalUrl(slug: string): string {
  return `${SITE_ORIGIN}${officialPath(slug)}`;
}

/**
 * schema.org JSON-LD: a ProfilePage about the official (Person) with an
 * Officials › Name breadcrumb. The job title is left out once the term is over.
 */
export function officialJsonLd(
  official: Official,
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
    person.jobTitle = officeLabel(official);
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
      {
        "@type": "BreadcrumbList",
        "@id": `${url}#breadcrumb`,
        itemListElement: [
          {
            "@type": "ListItem",
            position: 1,
            name: "Elected officials",
            item: `${SITE_ORIGIN}${OFFICIALS_PATH}`,
          },
          {
            "@type": "ListItem",
            position: 2,
            name: official.name,
            item: url,
          },
        ],
      },
    ],
  };
}
