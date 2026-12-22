import type { OfficialResearchDocument } from "../research-types";
import type {
  Jurisdiction,
  OfficialsCoverage,
  StateOfficeKind,
  StateOfficial,
  StateOfficialsFile,
} from "../state-types";

/** An invented mayor with every optional fact unpublished. */
export function makeLocal(
  overrides: Partial<StateOfficial> = {},
): StateOfficial {
  return {
    slug: "pat-placeholder-elm-springs-ar",
    name: "Pat Placeholder",
    first_name: "Pat",
    last_name: "Placeholder",
    aliases: [],
    level: "municipal",
    branch: "executive",
    office: "mayor",
    title: "Mayor",
    seat: null,
    jurisdiction_id: "ar/elm-springs",
    party: null,
    nonpartisan: null,
    in_office_since: null,
    term_start: null,
    term_end: null,
    term_end_basis: null,
    elected: null,
    image_url: null,
    website: null,
    contact_url: null,
    email: null,
    phone: null,
    address: null,
    confidence: "single_source",
    links: [],
    sources: [{ title: "Example directory", url: "https://example.gov/list" }],
    ...overrides,
  };
}

function makePlace(
  id: string,
  name: string,
  kind: Jurisdiction["kind"],
  overrides: Partial<Jurisdiction> = {},
): Jurisdiction {
  return {
    id,
    slug: id.split("/").at(-1)!,
    name,
    kind,
    ocd_id: null,
    county_ids: [],
    population: null,
    website: null,
    ...overrides,
  };
}

const byLaw = { term_end: "2026-12-31", term_end_basis: "law" } as const;

const officials: StateOfficial[] = [
  makeLocal({
    slug: "ada-attorney-ar",
    name: "Ada Attorney",
    first_name: "Ada",
    last_name: "Attorney",
    level: "state",
    office: "attorney_general",
    title: "Attorney General",
    jurisdiction_id: "ar",
    party: "Republican",
    in_office_since: "2023-01-10",
    term_start: "2023-01-10",
    term_end: "2027-01-12",
    term_end_basis: "source",
    elected: true,
    website: "https://example.gov/ag",
    phone: "501-555-0100",
    confidence: "confirmed",
  }),
  makeLocal({
    slug: "sal-senator-ar",
    name: "Sal Senator",
    first_name: "Sal",
    last_name: "Senator",
    level: "state",
    branch: "legislative",
    office: "state_senate",
    title: "State Senator",
    seat: "District 2",
    jurisdiction_id: "ar",
    party: "Democratic",
  }),
  makeLocal({
    slug: "tess-senator-ar",
    name: "Tess Tenth",
    first_name: "Tess",
    last_name: "Tenth",
    level: "state",
    branch: "legislative",
    office: "state_senate",
    title: "State Senator",
    seat: "District 10",
    jurisdiction_id: "ar",
    party: "Republican",
  }),
  makeLocal({
    slug: "jo-judge-ar",
    name: "Jo Judge",
    first_name: "Jo",
    last_name: "Judge",
    level: "state",
    branch: "judicial",
    office: "trial_court",
    title: "Circuit Judge",
    seat: "Division 1",
    jurisdiction_id: "ar/judicial-circuit-19-west",
    nonpartisan: true,
  }),
  makeLocal({
    slug: "cody-county-elm-county-ar",
    name: "Cody County",
    first_name: "Cody",
    last_name: "County",
    level: "county",
    office: "county_executive",
    title: "County Judge",
    jurisdiction_id: "ar/elm-county",
    party: "Republican",
    phone: "479-555-0101",
    email: "judge@example.gov",
    address: "1 Courthouse Square, Elm, AR 72700",
    ...byLaw,
  }),
  // Two offices held as one, under a long title.
  makeLocal({
    slug: "cleo-clerk-elm-county-ar",
    name: "Cleopatra Montgomery-Featherstonehaugh",
    first_name: "Cleopatra",
    last_name: "Montgomery-Featherstonehaugh",
    aliases: ["Cleo Montgomery"],
    level: "county",
    office: "county_clerk",
    title: "County and Circuit Clerk, Recorder and Ex Officio Probate Clerk",
    jurisdiction_id: "ar/elm-county",
    phone: "479-555-0102 ext. 14",
    ...byLaw,
  }),
  ...[1, 2, 10].map((district) =>
    makeLocal({
      slug: `jp-${district}-elm-county-ar`,
      name: `Justice Number${district}`,
      first_name: "Justice",
      last_name: `Number${district}`,
      level: "county",
      branch: "legislative",
      office: "county_legislator",
      title: "Justice of the Peace",
      seat: `District ${district}`,
      jurisdiction_id: "ar/elm-county",
      phone: district === 1 ? "479-555-0110" : null,
      ...byLaw,
    }),
  ),
  makeLocal({ phone: "479-555-0120", ...byLaw }),
  makeLocal({
    slug: "al-alder-elm-springs-ar",
    name: "Al Alder",
    first_name: "Al",
    last_name: "Alder",
    branch: "legislative",
    office: "city_council",
    title: "Council Member",
    seat: "Ward 1, Position 2",
    elected: false,
    nonpartisan: true,
  }),
  makeLocal({
    slug: "sky-school-elm-springs-school-district-ar",
    name: "Sky School",
    first_name: "Sky",
    last_name: "School",
    level: "school",
    branch: "legislative",
    office: "school_board",
    title: "School Board Member",
    seat: "Zone 3",
    jurisdiction_id: "ar/elm-springs-school-district",
    nonpartisan: true,
  }),
];

function coverage(
  jurisdiction_id: string,
  office: StateOfficeKind,
  status: OfficialsCoverage["status"],
  found: number,
  expected: number | null = null,
  vacant = 0,
): OfficialsCoverage {
  return {
    jurisdiction_id,
    office,
    expected,
    found,
    vacant,
    status,
    note: null,
  };
}

/** Every level of an invented Arkansas, with its gaps. */
export const STATE_FIXTURE: StateOfficialsFile = {
  schema_version: "state_officials.v1",
  state: "AR",
  as_of: "2026-12-22",
  jurisdictions: [
    makePlace("ar", "Arkansas", "state"),
    makePlace(
      "ar/judicial-circuit-19-west",
      "19th Judicial Circuit West",
      "judicial_district",
      { county_ids: ["ar/elm-county"] },
    ),
    makePlace("ar/elm-county", "Elm County", "county", {
      population: 284333,
      website: "https://example.gov/elm",
    }),
    makePlace("ar/elm-springs", "Elm Springs", "municipality", {
      county_ids: ["ar/elm-county"],
      population: 2361,
    }),
    makePlace(
      "ar/elm-springs-school-district",
      "Elm Springs School District",
      "school_district",
      { county_ids: ["ar/elm-county"] },
    ),
    // Known to exist, nobody found: it must not get an empty page.
    makePlace("ar/quiet-corner", "Quiet Corner", "municipality", {
      county_ids: ["ar/elm-county"],
    }),
  ],
  officials,
  coverage: [
    coverage("ar", "attorney_general", "complete", 1, 1),
    coverage("ar", "state_senate", "partial", 2, 35, 1),
    coverage("ar", "state_house", "not_started", 0, 100),
    coverage("ar/judicial-circuit-19-west", "trial_court", "partial", 1),
    coverage("ar/elm-county", "county_executive", "complete", 1, 1),
    coverage("ar/elm-county", "county_clerk", "complete", 1, 1),
    coverage("ar/elm-county", "county_legislator", "partial", 3, 15, 1),
    coverage("ar/elm-county", "sheriff", "not_found", 0, 1),
    coverage("ar/elm-county", "constable", "not_started", 0),
    coverage("ar/elm-springs", "mayor", "complete", 1, 1),
    coverage("ar/elm-springs", "city_council", "partial", 1),
    coverage("ar/quiet-corner", "mayor", "not_found", 0, 1),
    coverage("ar/elm-springs-school-district", "school_board", "partial", 1, 5),
  ],
};

const source = {
  url: "https://example.gov/order-1",
  type: "government" as const,
  title: "Order 1",
  last_accessed: "2026-12-20T00:00:00Z",
  is_fresh: true,
};

export function makeResearchDocument(
  overrides: Partial<OfficialResearchDocument> = {},
): OfficialResearchDocument {
  return {
    schema_version: "official_research.v1",
    slug: "cody-county-elm-county-ar",
    name: "Cody County",
    office_label: "County Judge, Elm County, Arkansas",
    updated_utc: "2026-12-20T04:04:27Z",
    summary: "Cody County is an invented county judge.",
    summary_sources: [source],
    issues: {
      Healthcare: {
        stance: "Backed an invented clinic. Signed an order to open it.",
        confidence: "high",
        sources: [source],
      },
      Economy: {
        stance: "No public position found.",
        confidence: "low",
        sources: [],
      },
    },
    issues_not_applicable: ["Foreign Policy", "Immigration"],
    actions: [
      {
        title: "Opened a road",
        description: "Signed the order that opened an invented road.",
        date: "2025-03-01",
        issue: "Local Issues",
        sources: [source],
      },
      {
        title: "Cut a budget",
        description: "Proposed an invented budget.",
        date: "2026-02-01",
        issue: null,
        sources: [],
      },
    ],
    reviews: [],
    validation_grade: null,
    ...overrides,
  };
}
