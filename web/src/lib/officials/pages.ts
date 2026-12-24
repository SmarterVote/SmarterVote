/**
 * What the officials pages send to the browser. The builders run at build
 * time; nothing here imports data, so the types and small helpers are safe in
 * client code.
 */
import type { StateData } from "./data.server";
import type { Official, OfficialsFile } from "./types";
import type {
  GovernmentLevel,
  Jurisdiction,
  OfficialsCoverage,
  StateOfficeKind,
  StateOfficial,
} from "./state-types";
import {
  allStateNames,
  officeTitle,
  officialStateName,
  ordinal,
} from "./labels";
import {
  OFFICE_ORDER,
  OFFICE_PLURALS,
  PLACE_SECTIONS,
  STATE_SECTIONS,
  compareSeatText,
  type OfficeSection,
} from "./offices";
import { OFFICIALS_PATH, placePath, statePath } from "./paths";
import { phoneHref } from "./terms";

/** One person in a list. `role` says only what the heading above does not. */
export interface PersonRow {
  slug: string;
  name: string;
  role: string;
  party?: string;
  image?: string;
  phone?: string;
  termEnd: string | null;
}

export interface PlaceLink {
  name: string;
  href: string;
}

export interface PeopleSection {
  id: string;
  heading: string;
  people: PersonRow[];
  /** Plain sentences about vacant seats and missing people. */
  notes: string[];
  /** Set instead of `people` when the section is split up. */
  groups?: PeopleGroup[];
}

/** People listed under their own heading, by court or circuit where it helps. */
export interface PeopleGroup {
  id: string;
  heading: string;
  count: number;
  notes: string[];
  areas: PeopleArea[];
}

export interface PeopleArea {
  /** "Fourth Judicial Circuit"; empty when the group is one plain list. */
  name: string;
  /** "Madison and Washington counties". */
  detail: string;
  people: PersonRow[];
}

/** Everyone in a section, whether or not it is split up. */
export function sectionPeople(section: PeopleSection): PersonRow[] {
  return section.groups
    ? section.groups.flatMap(({ areas }) => areas.flatMap((a) => a.people))
    : section.people;
}

// ---------------------------------------------------------------------------
// Rows
// ---------------------------------------------------------------------------

export function federalRow(official: Official, role: string): PersonRow {
  return {
    slug: official.slug,
    name: official.name,
    role,
    party: official.party,
    ...(official.image_url ? { image: official.image_url } : {}),
    termEnd: official.term_end,
  };
}

export function localRow(
  official: StateOfficial,
  role: string,
  withPhone = false,
): PersonRow {
  return {
    slug: official.slug,
    name: official.name,
    role,
    ...(official.party ? { party: official.party } : {}),
    ...(official.image_url ? { image: official.image_url } : {}),
    ...(withPhone && official.phone ? { phone: official.phone } : {}),
    termEnd: official.term_end,
  };
}

/** "3rd District", "At-large district", "Delegate". */
export function districtRole(
  seat: Pick<Official, "office" | "state" | "district">,
): string {
  const title = officeTitle(seat);
  if (title !== "U.S. Representative") return title;
  if (seat.district === null) return title;
  return seat.district === 0
    ? "At-large district"
    : `${ordinal(seat.district)} District`;
}

const byState = (a: Official, b: Official) =>
  (officialStateName(a.state) ?? "").localeCompare(
    officialStateName(b.state) ?? "",
    "en",
  ) || a.last_name.localeCompare(b.last_name, "en");

// ---------------------------------------------------------------------------
// /officials/
// ---------------------------------------------------------------------------

const LEVEL_WORDS: ReadonlyArray<[GovernmentLevel, string]> = [
  ["state", "state"],
  ["county", "county"],
  ["municipal", "city"],
  ["school", "school"],
];

export interface StateTile {
  code: string;
  name: string;
  /** True when we hold state and local officials, not only federal ones. */
  local: boolean;
}

export interface OfficialsHomeData {
  asOf: string;
  /** Build date; the browser replaces it with the real one on hydration. */
  today: string;
  executives: PersonRow[];
  senators: PersonRow[];
  governors: PersonRow[];
  states: StateTile[];
  house: { members: number; vacant: number };
  senateVacant: number;
  /** States with more than federal officials, and the levels found there. */
  local: { states: string[]; levels: string[] };
}

export function officialsHome(
  file: OfficialsFile,
  states: readonly StateData[],
  today: string,
): OfficialsHomeData {
  const inOffice = (office: Official["office"]) =>
    file.officials.filter((official) => official.office === office);
  const vacant = (office: Official["office"]) =>
    file.vacancies.filter((seat) => seat.office === office).length;
  const collected = new Set(states.map(({ file: state }) => state.state));
  const stateRow = (official: Official) =>
    federalRow(official, officialStateName(official.state) ?? "");
  return {
    asOf: file.as_of,
    today,
    executives: [
      ...inOffice("president").map((o) => federalRow(o, "President")),
      ...inOffice("vice_president").map((o) => federalRow(o, "Vice President")),
    ],
    senators: inOffice("us_senate").sort(byState).map(stateRow),
    governors: inOffice("governor").sort(byState).map(stateRow),
    states: allStateNames()
      .map(({ code, name }) => ({ code, name, local: collected.has(code) }))
      .sort((a, b) => a.name.localeCompare(b.name, "en")),
    house: {
      members: inOffice("us_house").length,
      vacant: vacant("us_house"),
    },
    senateVacant: vacant("us_senate"),
    local: {
      states: [...collected]
        .map((code) => officialStateName(code) ?? code)
        .sort(),
      levels: LEVEL_WORDS.filter(([level]) =>
        states.some((state) =>
          state.file.officials.some((official) => official.level === level),
        ),
      ).map(([, word]) => word),
    },
  };
}

/** The number everyone in a list gives, to show once instead of on each. */
export function sharedPhone(people: readonly PersonRow[]): string | null {
  const numbers = new Set(people.map(({ phone }) => phone));
  const [number] = numbers;
  return people.length > 1 && numbers.size === 1 && phoneHref(number)
    ? number!
    : null;
}

/** What the site's home page says about officials. */
export interface HomeOfficials {
  /** Codes of the states where we have local officials. */
  localStates: string[];
  groups: Array<{ name: string; count: number; detail: string; href: string }>;
}

export function homeOfficials(
  file: OfficialsFile,
  states: readonly StateData[],
): HomeOfficials {
  const count = (office: Official["office"]) =>
    file.officials.filter((official) => official.office === office).length;
  return {
    localStates: states.map(({ file: state }) => state.state),
    groups: [
      {
        name: "Senators",
        count: count("us_senate"),
        detail: "Two for each state",
        href: `${OFFICIALS_PATH}#senate`,
      },
      {
        name: "Representatives",
        count: count("us_house"),
        detail: "U.S. House, by state and district",
        href: `${OFFICIALS_PATH}#house`,
      },
      {
        name: "Governors",
        count: count("governor"),
        detail: "States and territories",
        href: `${OFFICIALS_PATH}#governor`,
      },
      ...states.map(({ file: state }) => ({
        name: `${officialStateName(state.state)} officials`,
        count: state.officials.length,
        detail: "State, county, city and school",
        href: statePath(state.state),
      })),
    ],
  };
}

// ---------------------------------------------------------------------------
// Coverage, in words
// ---------------------------------------------------------------------------

const lower = (text: string) => text.charAt(0).toLowerCase() + text.slice(1);

export function listText(items: readonly string[]): string {
  if (items.length < 3) return items.join(" and ");
  return `${items.slice(0, -1).join(", ")} and ${items.at(-1)}`;
}

function sum(
  rows: readonly OfficialsCoverage[],
  field: "found" | "vacant",
): number {
  return rows.reduce((total, row) => total + row[field], 0);
}

/** What the place calls an office ("Alderman"), else its general name. */
function officeName(
  office: StateOfficeKind,
  people: readonly StateOfficial[],
): string {
  const titles = new Set(
    people.filter((p) => p.office === office).map((p) => p.title),
  );
  return titles.size === 1 ? [...titles][0] : lower(OFFICE_PLURALS[office]);
}

const ONE_PERSON_OFFICES: ReadonlySet<StateOfficeKind> = new Set([
  "sheriff",
  "county_clerk",
  "court_clerk",
  "assessor",
  "collector",
  "county_treasurer",
  "coroner",
  "surveyor",
  "city_clerk",
  "city_treasurer",
  "city_attorney",
]);

/**
 * One place's gaps. "Not collected" and "looked, found nothing" are different
 * statements, and neither says the office does not exist.
 */
export function coverageNotes(
  rows: readonly OfficialsCoverage[],
  people: readonly StateOfficial[],
): string[] {
  const notes: string[] = [];
  const offices = OFFICE_ORDER.filter((office) =>
    rows.some((row) => row.office === office),
  );
  for (const office of offices) {
    // Courts have a row per district; the reader wants one sentence.
    const mine = rows.filter((row) => row.office === office);
    const found = sum(mine, "found");
    const vacant = sum(mine, "vacant");
    const name = offices.length > 1 ? officeName(office, people) : null;
    if (vacant > 0)
      notes.push(
        `${vacant === 1 ? "1 seat is" : `${vacant} seats are`} vacant${name ? `: ${name}` : ""}.`,
      );
    // "Not a separate post here: the sheriff also serves as collector."
    if (found === 0 && mine.length === 1 && mine[0].status === "complete") {
      if (mine[0].note) notes.push(mine[0].note);
      continue;
    }
    if (!mine.some((row) => row.status === "partial")) continue;
    // With one post and its holder found, an unknown total is not a gap.
    if (ONE_PERSON_OFFICES.has(office) && found === 1) continue;
    if (found === 0) {
      notes.push(`We have not found any yet${name ? `: ${name}` : ""}.`);
      continue;
    }
    const expected = mine.every((row) => row.expected !== null)
      ? mine.reduce((total, row) => total + (row.expected ?? 0), 0)
      : null;
    notes.push(
      expected !== null && expected > found + vacant
        ? `We have found ${found} of ${expected} seats${name ? `: ${name}` : ""}.`
        : `This list may be incomplete${name ? `: ${name}` : ""}.`,
    );
  }
  // An office found anywhere is covered above; these are the ones with nobody.
  const named = (status: OfficialsCoverage["status"]) =>
    offices
      .filter((office) => {
        const mine = rows.filter((row) => row.office === office);
        return (
          sum(mine, "found") === 0 && mine.some((row) => row.status === status)
        );
      })
      .map((office) => lower(OFFICE_PLURALS[office]));
  const missing = named("not_found");
  if (missing.length > 0)
    notes.push(
      offices.length > 1
        ? `We looked for these and found no reliable source: ${listText(missing)}.`
        : "We looked and found no reliable source.",
    );
  const pending = named("not_started");
  if (pending.length > 0)
    notes.push(
      offices.length > 1
        ? `We have not collected these yet: ${listText(pending)}.`
        : "We have not collected these yet.",
    );
  return notes;
}

export interface CoverageLine {
  label: string;
  text: string;
}

const LOCAL_OFFICES = new Set(
  PLACE_SECTIONS.flatMap((section) => section.offices).filter(
    (office) =>
      !STATE_SECTIONS.some((section) => section.offices.includes(office)),
  ),
);

/** Statewide roll-up of local coverage, one line per office. */
export function localCoverage(state: StateData): CoverageLine[] {
  return OFFICE_ORDER.filter((office) => LOCAL_OFFICES.has(office)).flatMap(
    (office) => {
      const rows = state.file.coverage.filter((row) => row.office === office);
      if (rows.length === 0) return [];
      const label = OFFICE_PLURALS[office];
      const found = sum(rows, "found");
      const vacant = sum(rows, "vacant");
      if (found === 0 && rows.every((row) => row.status === "not_started"))
        return [{ label, text: "Not collected yet" }];
      if (found === 0)
        return [{ label, text: "Looked for; no reliable source found" }];
      const known = rows.every((row) => row.expected !== null);
      const expected = rows.reduce((n, row) => n + (row.expected ?? 0), 0);
      return [
        {
          label,
          text: [
            known && expected > 0
              ? `${found.toLocaleString("en-US")} of ${expected.toLocaleString("en-US")} seats`
              : `${found.toLocaleString("en-US")} found; total not known`,
            vacant > 0 ? `${vacant} vacant` : "",
          ]
            .filter(Boolean)
            .join(", "),
        },
      ];
    },
  );
}

// ---------------------------------------------------------------------------
// /officials/state/<code>/
// ---------------------------------------------------------------------------

export interface HouseSeat {
  district: number | null;
  role: string;
  /** Null when the seat is vacant. */
  person: PersonRow | null;
}

/** [slug, name]: hundreds of these are sent, so they stay small. */
export type PlaceTuple = [slug: string, name: string];

export interface StatePageData {
  code: string;
  name: string;
  /** When the federal delegation and governor were read. */
  asOf: string;
  /** When state and local officials were read; null when not collected. */
  localAsOf: string | null;
  today: string;
  national: PersonRow[];
  governor: PersonRow | null;
  senators: PersonRow[];
  house: HouseSeat[];
  sections: PeopleSection[];
  counties: PlaceTuple[];
  cities: PlaceTuple[];
  schools: PlaceTuple[];
  /** Places we know of but have no officials for. */
  uncollected: string[];
  coverage: CoverageLine[];
}

const LOCAL_KINDS = new Set(["county", "municipality", "school_district"]);

/** Counties, cities and school districts get a page once we know someone there. */
export function hasOwnPage(place: Jurisdiction, state: StateData): boolean {
  return LOCAL_KINDS.has(place.kind) && !!state.officials.get(place.id)?.length;
}

/** Whoever leads a body comes first: its chief justice, president or chair. */
function leaderRank(title: string): number {
  if (/\bvice\b/i.test(title)) return 1;
  return /^chief\b|\b(president|chair\w*)\b/i.test(title) ? 0 : 2;
}

function sortOfficials(a: StateOfficial, b: StateOfficial): number {
  return (
    OFFICE_ORDER.indexOf(a.office) - OFFICE_ORDER.indexOf(b.office) ||
    leaderRank(a.title) - leaderRank(b.title) ||
    a.title.localeCompare(b.title, "en") ||
    compareSeatText(a.seat, b.seat) ||
    a.last_name.localeCompare(b.last_name, "en")
  );
}

/** "Justice of the Peace" gives "Justices of the Peace". */
function pluralTitle(title: string): string {
  return /^\w+ of /.test(title) ? title.replace(" of ", "s of ") : `${title}s`;
}

/** The title everyone has, when there are several of them. */
function sharedTitleOf(people: readonly StateOfficial[]): string | null {
  const titles = new Set(people.map((official) => official.title));
  return titles.size === 1 && people.length > 1 ? [...titles][0] : null;
}

/** "Madison and Washington counties". */
function countiesText(
  ids: readonly string[],
  places: ReadonlyMap<string, Jurisdiction>,
): string {
  const names = ids.map((id) => places.get(id)?.name ?? "").filter(Boolean);
  if (names.length < 2) return names.join("");
  return names.every((name) => name.endsWith(" County"))
    ? `${listText(names.map((name) => name.replace(/ County$/, "")))} counties`
    : listText(names);
}

/** One group of a long section; judges are listed by circuit or district. */
function buildGroup(
  group: OfficeSection,
  officials: readonly StateOfficial[],
  coverage: readonly OfficialsCoverage[],
  places: ReadonlyMap<string, Jurisdiction>,
): PeopleGroup {
  const people = officials
    .filter((official) => group.offices.includes(official.office))
    .sort(sortOfficials);
  const title = sharedTitleOf(people);
  const byArea = new Map<string, StateOfficial[]>();
  for (const official of people) {
    const area = places.get(official.jurisdiction_id);
    const key = area?.kind === "judicial_district" ? area.id : "";
    byArea.set(key, [...(byArea.get(key) ?? []), official]);
  }
  const areas = [...byArea]
    .sort(([a], [b]) => a.localeCompare(b, "en", { numeric: true }))
    .map(([id, members]) => ({
      name: places.get(id)?.name ?? "",
      detail: countiesText(places.get(id)?.county_ids ?? [], places),
      members,
    }));
  const row = (official: StateOfficial, area = "") =>
    localRow(
      official,
      [title ? null : official.title, area, official.seat]
        .filter(Boolean)
        .join(", "),
    );
  // One person per circuit: a single list says it in fewer lines.
  const flat = areas.every(({ members }) => members.length === 1);
  return {
    id: group.id,
    heading:
      title && group.offices.length === 1 && byArea.size > 0 && !byArea.has("")
        ? pluralTitle(title)
        : group.heading,
    count: people.length,
    notes: coverageNotes(
      coverage.filter((entry) => group.offices.includes(entry.office)),
      people,
    ),
    areas: flat
      ? [
          {
            name: "",
            detail: "",
            people: areas.map(({ name, detail, members }) =>
              row(members[0], detail ? `${name} (${detail})` : name),
            ),
          },
        ]
      : areas.map(({ name, detail, members }) => ({
          name,
          detail,
          people: members.map((official) => row(official)),
        })),
  };
}

/**
 * People and notes for each section that has either. When everyone in a
 * section shares a title the heading says it and rows show only the seat.
 */
function buildSections(
  layout: readonly OfficeSection[],
  officials: readonly StateOfficial[],
  coverage: readonly OfficialsCoverage[],
  places: ReadonlyMap<string, Jurisdiction>,
  withPhone: boolean,
): PeopleSection[] {
  // Nobody is dropped because their office was filed under an unexpected level.
  const placed = new Set(layout.flatMap((section) => section.offices));
  const leftover: OfficeSection = {
    id: "other-offices",
    heading: "Other offices",
    offices: OFFICE_ORDER.filter((office) => !placed.has(office)),
  };
  return [...layout, leftover].flatMap((section): PeopleSection[] => {
    if (section.groups) {
      const groups = section.groups.map((group) =>
        buildGroup(group, officials, coverage, places),
      );
      const { id, heading } = section;
      const found = groups.filter(({ count }) => count > 0);
      return [
        ...(found.length > 0
          ? [{ id, heading, people: [], notes: [], groups: found }]
          : []),
        // Nobody found: these are listed with the other gaps.
        ...groups
          .filter(({ count, notes }) => count === 0 && notes.length > 0)
          .map(({ id, heading, notes }) => ({
            id,
            heading,
            notes,
            people: [],
          })),
      ];
    }
    const people = officials
      .filter((official) => section.offices.includes(official.office))
      .sort(sortOfficials);
    const rows = coverage.filter((row) => section.offices.includes(row.office));
    if (people.length === 0 && rows.length === 0) return [];
    const isBody = section.id === "body";
    const sharedTitle = isBody ? sharedTitleOf(people) : null;
    const offices = [...new Set(people.map((official) => official.office))];
    const anySeat = people.some((official) => official.seat);
    return [
      {
        id: section.id,
        // The rows leave a shared title out, so the heading carries it.
        heading: sharedTitle
          ? pluralTitle(sharedTitle)
          : isBody && offices.length === 1
            ? OFFICE_PLURALS[offices[0]]
            : section.heading,
        people: people.map((official) => {
          const place = places.get(official.jurisdiction_id);
          const district =
            place?.kind === "judicial_district" &&
            !official.seat?.includes(place.name)
              ? place.name
              : null;
          const role = [
            sharedTitle ? null : official.title,
            district,
            official.seat ??
              (sharedTitle && anySeat ? "Seat not listed" : null),
          ].filter(Boolean);
          return localRow(official, role.join(", "), withPhone);
        }),
        notes: coverageNotes(rows, people),
      },
    ];
  });
}

const byName = (a: PlaceTuple, b: PlaceTuple) =>
  a[1].localeCompare(b[1], "en", { numeric: true });

export function statePage(
  code: string,
  file: OfficialsFile,
  state: StateData | null,
  today: string,
): StatePageData {
  const upper = code.toUpperCase();
  const mine = file.officials.filter((official) => official.state === upper);
  const house: HouseSeat[] = [
    ...mine
      .filter((official) => official.office === "us_house")
      .map((official) => ({
        district: official.district,
        role: districtRole(official),
        person: federalRow(official, districtRole(official)),
      })),
    ...file.vacancies
      .filter((seat) => seat.office === "us_house" && seat.state === upper)
      .map((seat) => ({
        district: seat.district,
        role: districtRole(seat),
        person: null,
      })),
  ].sort((a, b) => (a.district ?? 0) - (b.district ?? 0));
  const governor = mine.find((official) => official.office === "governor");
  const placesOf = (kind: Jurisdiction["kind"]): PlaceTuple[] =>
    (state?.file.jurisdictions ?? [])
      .filter((place) => place.kind === kind && hasOwnPage(place, state!))
      .map((place): PlaceTuple => [place.slug, place.name])
      .sort(byName);
  const isLocal = (id: string) =>
    LOCAL_KINDS.has(state?.places.get(id)?.kind ?? "");
  return {
    code: upper,
    name: officialStateName(upper) ?? upper,
    asOf: file.as_of,
    localAsOf: state?.file.as_of ?? null,
    today,
    national: file.officials
      .filter((official) => official.state === null)
      .sort((a) => (a.office === "president" ? -1 : 1))
      .map((official) =>
        federalRow(
          official,
          official.office === "president" ? "President" : "Vice President",
        ),
      ),
    governor: governor ? federalRow(governor, "Governor") : null,
    senators: mine
      .filter((official) => official.office === "us_senate")
      .sort((a, b) => a.last_name.localeCompare(b.last_name, "en"))
      .map((official) => federalRow(official, "U.S. Senator")),
    house,
    sections: state
      ? buildSections(
          STATE_SECTIONS,
          state.file.officials.filter((o) => !isLocal(o.jurisdiction_id)),
          // Statewide rows for local offices are in the coverage table.
          state.file.coverage.filter(
            (row) =>
              !isLocal(row.jurisdiction_id) && !LOCAL_OFFICES.has(row.office),
          ),
          state.places,
          false,
        )
      : [],
    counties: placesOf("county"),
    cities: placesOf("municipality"),
    schools: placesOf("school_district"),
    uncollected: (state?.file.jurisdictions ?? [])
      .filter(
        (place) => LOCAL_KINDS.has(place.kind) && !hasOwnPage(place, state!),
      )
      .map((place) => place.name)
      .sort((a, b) => a.localeCompare(b, "en")),
    coverage: state ? localCoverage(state) : [],
  };
}

/** The visitor's House seat: the only one the state has, or the numbered one. */
export function houseSeatFor(
  house: readonly HouseSeat[],
  districtCode: string,
): HouseSeat | null {
  const district = Number(districtCode);
  return (
    house.find((seat) => (seat.district ?? 0) === district) ??
    (house.length === 1 && district === 0 ? house[0] : null)
  );
}

// ---------------------------------------------------------------------------
// /officials/state/<code>/<place>/
// ---------------------------------------------------------------------------

export interface PlacePageData {
  code: string;
  stateName: string;
  slug: string;
  name: string;
  kind: Jurisdiction["kind"];
  population: number | null;
  website: string | null;
  /** The one number listed for everybody, shown once instead of on each row. */
  phone: string | null;
  asOf: string;
  today: string;
  /** Counties a city or district lies in. */
  counties: PlaceLink[];
  sections: PeopleSection[];
  /** Judges, prosecutors and legislators whose district includes the county. */
  covering: PeopleGroup[];
  cities: PlaceLink[];
  schools: PlaceLink[];
  /** Other places of the same kind sharing a county. */
  neighbours: PlaceLink[];
}

const NEIGHBOUR_LIMIT = 12;

export function placePage(
  place: Jurisdiction,
  state: StateData,
  today: string,
): PlacePageData {
  const { file, places } = state;
  const link = (other: Jurisdiction): PlaceLink => ({
    name: other.name,
    href: placePath(file.state, other.slug),
  });
  const linked = file.jurisdictions
    .filter((other) => other.id !== place.id && hasOwnPage(other, state))
    .sort((a, b) => a.name.localeCompare(b.name, "en", { numeric: true }));
  const inside = (kind: Jurisdiction["kind"]) =>
    place.kind === "county"
      ? linked
          .filter((o) => o.kind === kind && o.county_ids.includes(place.id))
          .map(link)
      : [];
  const officials = state.officials.get(place.id) ?? [];
  const coverage = file.coverage.filter(
    (row) => row.jurisdiction_id === place.id,
  );
  const phones = new Set(officials.map((official) => official.phone));
  const shared = officials.length > 2 && phones.size === 1;
  return {
    code: file.state,
    stateName: officialStateName(file.state) ?? file.state,
    slug: place.slug,
    name: place.name,
    kind: place.kind,
    population: place.population,
    website: place.website,
    phone: shared ? [...phones][0] : null,
    asOf: file.as_of,
    today,
    counties: linked.filter((o) => place.county_ids.includes(o.id)).map(link),
    sections: buildSections(
      PLACE_SECTIONS,
      officials,
      coverage,
      places,
      !shared,
    ),
    covering:
      place.kind === "county"
        ? buildSections(
            STATE_SECTIONS,
            file.officials.filter((official) => {
              const area = places.get(official.jurisdiction_id);
              return (
                (area?.kind === "judicial_district" ||
                  area?.kind === "legislative_district") &&
                area.county_ids.includes(place.id)
              );
            }),
            [],
            places,
            false,
          ).flatMap((section) => section.groups ?? [])
        : [],
    cities: inside("municipality"),
    schools: inside("school_district"),
    neighbours:
      place.kind === "county"
        ? []
        : linked
            .filter(
              (other) =>
                other.kind === place.kind &&
                other.county_ids.some((id) => place.county_ids.includes(id)),
            )
            .slice(0, NEIGHBOUR_LIMIT)
            .map(link),
  };
}

/** One place in a county's file: what the address results show of it. */
export type CountyPlace = Pick<
  PlacePageData,
  "slug" | "name" | "kind" | "phone" | "sections"
>;

/** The county, its cities and its school districts, for the address results. */
export function countyPlaces(
  county: Jurisdiction,
  state: StateData,
): CountyPlace[] {
  return state.file.jurisdictions
    .filter(
      (place) =>
        hasOwnPage(place, state) &&
        (place.id === county.id || place.county_ids.includes(county.id)),
    )
    .map((place) => {
      const { slug, name, kind, phone, sections } = placePage(place, state, "");
      return { slug, name, kind, phone, sections };
    });
}

/** People who serve alongside an official, for the foot of a profile. */
export interface Colleagues {
  heading: string;
  people: PersonRow[];
  href: string;
  linkText: string;
}

const COLLEAGUE_LIMIT = 6;

export function federalColleagues(
  official: Official,
  file: OfficialsFile,
): Colleagues | null {
  const name = officialStateName(official.state);
  if (!official.state || !name) {
    const people = file.officials
      .filter((o) => o.state === null && o.slug !== official.slug)
      .map((o) => federalRow(o, officeTitle(o)));
    return people.length > 0
      ? {
          heading: "Serving alongside",
          people,
          href: "/officials/",
          linkText: "All officials",
        }
      : null;
  }
  const order = ["governor", "us_senate", "us_house"];
  return {
    heading: `Also representing ${name}`,
    people: file.officials
      .filter((o) => o.state === official.state && o.slug !== official.slug)
      .sort(
        (a, b) =>
          order.indexOf(a.office) - order.indexOf(b.office) ||
          (a.district ?? 0) - (b.district ?? 0),
      )
      .slice(0, COLLEAGUE_LIMIT)
      .map((o) =>
        federalRow(
          o,
          o.office === "us_house" ? districtRole(o) : officeTitle(o),
        ),
      ),
    href: statePath(official.state),
    linkText: `All ${name} officials`,
  };
}

export function localColleagues(
  official: StateOfficial,
  state: StateData,
): Colleagues {
  const place = state.places.get(official.jurisdiction_id);
  const stateName = officialStateName(state.file.state) ?? state.file.state;
  const own = place && hasOwnPage(place, state) ? place : null;
  const section = STATE_SECTIONS.find((s) =>
    s.offices.includes(official.office),
  );
  const anchor =
    section?.groups?.find((g) => g.offices.includes(official.office)) ??
    section;
  const bench = state.officials.get(official.jurisdiction_id) ?? [];
  // Statewide officials and legislators are listed together on the state page;
  // judges sit with their own court first.
  const pool = own
    ? (state.officials.get(own.id) ?? [])
    : place?.kind === "judicial_district" && bench.length > 1
      ? bench
      : state.file.officials.filter((o) =>
          section?.id === "statewide"
            ? section.offices.includes(o.office)
            : o.office === official.office,
        );
  const sorted = [...pool].sort(sortOfficials);
  const others = sorted.filter((o) => o.slug !== official.slug);
  // Legislatures and courts are long: show the seats on either side.
  const at = sorted.findIndex((o) => o.slug === official.slug);
  const start = own
    ? 0
    : Math.max(
        0,
        Math.min(at - COLLEAGUE_LIMIT / 2, others.length - COLLEAGUE_LIMIT),
      );
  return {
    heading: own
      ? `Also serving ${own.name}`
      : section?.id === "statewide"
        ? "Other statewide officials"
        : pool === bench
          ? `Also serving ${place!.name}`
          : "Others in this office",
    people: others.slice(start, start + COLLEAGUE_LIMIT).map((o) => {
      const area = state.places.get(o.jurisdiction_id);
      const court =
        // The heading names the court when everyone sits on it.
        pool !== bench &&
        area?.kind === "judicial_district" &&
        !o.seat?.includes(area.name)
          ? area.name
          : null;
      return localRow(o, [o.title, court, o.seat].filter(Boolean).join(", "));
    }),
    href: own
      ? placePath(state.file.state, own.slug)
      : `${statePath(state.file.state)}${anchor ? `#${anchor.id}` : ""}`,
    linkText: own ? `All ${own.name} officials` : `All ${stateName} officials`,
  };
}
