import type { RaceSummary } from "$lib/types";
import type { Official, OfficialsFile } from "../types";

/** An invented House member (Georgia 5th) with every optional field unset. */
export function makeOfficial(overrides: Partial<Official> = {}): Official {
  const official: Official = {
    slug: "dana-example",
    bioguide: null,
    name: "Dana Example",
    first_name: "Dana",
    last_name: "Example",
    aliases: [],
    party: "Democratic",
    caucus: null,
    office: "us_house",
    state: "GA",
    district: 5,
    non_voting: false,
    in_office_since: "2021-01-03",
    term_start: "2025-01-03",
    term_end: "2027-01-03",
    elected: true,
    image_url: null,
    website: null,
    contact_url: null,
    phone: null,
    address: null,
    terms: [],
    links: [],
    sources: [{ title: "Example source", url: "https://example.gov/dana" }],
    ...overrides,
  };
  if (!overrides.terms)
    official.terms = [
      {
        office: official.office,
        state: official.state,
        district: official.district,
        party: official.party,
        start: official.term_start,
        end: official.term_end,
      },
    ];
  return official;
}

type CandidateInput = [name: string, party: string, incumbent?: boolean];

export function makeSummary(
  id: string,
  state: string,
  ...candidates: CandidateInput[]
): RaceSummary {
  return {
    id,
    state,
    election_date: "2026-11-03",
    updated_utc: "2026-10-11T04:04:27Z",
    candidates: candidates.map(([name, party, incumbent = false]) => ({
      name,
      party,
      incumbent,
    })),
  };
}

export const OFFICIALS_FIXTURE: OfficialsFile = {
  schema_version: "officials.v1",
  as_of: "2026-12-22",
  vacancies: [{ office: "us_house", state: "TX", district: 18 }],
  officials: [
    makeOfficial(),
    makeOfficial({
      slug: "alex-sample",
      name: "Alex Sample",
      first_name: "Alex",
      last_name: "Sample",
      aliases: ["Alexandra Sample"],
      party: "Republican",
      state: "TX",
      district: 7,
    }),
    makeOfficial({
      slug: "sam-senator",
      name: "Sam Senator",
      first_name: "Sam",
      last_name: "Senator",
      party: "Independent",
      caucus: "Democratic",
      office: "us_senate",
      state: "VT",
      district: null,
      term_end: "2031-01-03",
    }),
    makeOfficial({
      slug: "pat-president",
      name: "Pat President",
      first_name: "Pat",
      last_name: "President",
      party: "Republican",
      office: "president",
      state: null,
      district: null,
      term_start: "2025-01-20",
      term_end: "2029-01-20",
    }),
    makeOfficial({
      slug: "gov-ohio",
      name: "Gale Governor",
      first_name: "Gale",
      last_name: "Governor",
      party: "Republican",
      office: "governor",
      state: "OH",
      district: null,
      term_end: null,
    }),
  ],
};
