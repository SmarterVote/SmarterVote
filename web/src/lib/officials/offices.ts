/** Names, groups and plain descriptions of state and local offices. */
import type {
  GovernmentLevel,
  Jurisdiction,
  StateOfficeKind,
  StateOfficial,
} from "./state-types";
import { officialStateName } from "./labels";

/**
 * What the office does, in words that hold in every state. Duties differ by
 * state and city, so these say no more than the title itself supports.
 */
export const OFFICE_DESCRIPTIONS: Record<StateOfficeKind, string | null> = {
  lieutenant_governor:
    "The state's second-highest executive office, next in line to the governor.",
  attorney_general: "The state government's chief legal officer.",
  secretary_of_state:
    "Keeps the state's official records, often including elections and business filings.",
  treasurer: "Manages the state government's money and investments.",
  auditor: "Accounts for or reviews how state money is paid out.",
  other_state_executive: null,
  state_senate:
    "Votes on state laws and the state budget in the legislature's upper chamber.",
  state_house:
    "Votes on state laws and the state budget in the legislature's lower chamber.",
  supreme_court: "Sits on the state's highest court.",
  appeals_court: "Reviews decisions made by the state's trial courts.",
  trial_court: "Presides over trials and other cases in the state's courts.",
  limited_court:
    "Hears smaller cases, such as misdemeanors, traffic cases and small claims.",
  prosecutor: "Brings criminal cases on behalf of the state.",
  county_executive: "Heads the county government.",
  county_legislator:
    "Votes on the county's budget and local laws as a member of its governing body.",
  sheriff: "Heads the county's law enforcement office.",
  county_clerk:
    "Keeps the county's official records; in many counties this office also runs elections.",
  court_clerk: "Keeps the records of the county's courts.",
  assessor: "Sets the value of property for local taxes.",
  collector: "Collects local property taxes.",
  county_treasurer: "Receives and pays out the county's money.",
  coroner: "Investigates deaths that are sudden, violent or unexplained.",
  surveyor: "Surveys land and keeps records of boundaries for the county.",
  constable: "An elected local peace officer.",
  other_county: null,
  mayor: "Leads the city or town government.",
  city_council:
    "Votes on the city's budget and local laws as a member of its governing body.",
  city_clerk: "Keeps the city's official records and meeting minutes.",
  city_treasurer: "Receives and pays out the city's money.",
  city_attorney: "The city government's lawyer.",
  other_municipal: null,
  school_board:
    "Votes on the school district's budget, policies and superintendent.",
};

/** Plural name of an office kind, for headings and coverage notes. */
export const OFFICE_PLURALS: Record<StateOfficeKind, string> = {
  lieutenant_governor: "Lieutenant governor",
  attorney_general: "Attorney general",
  secretary_of_state: "Secretary of state",
  treasurer: "State treasurer",
  auditor: "State auditor",
  other_state_executive: "Other statewide offices",
  state_senate: "State senators",
  state_house: "State representatives",
  supreme_court: "Supreme court justices",
  appeals_court: "Appeals court judges",
  trial_court: "Trial court judges",
  limited_court: "Local court judges",
  prosecutor: "Prosecutors",
  county_executive: "County executives",
  county_legislator: "County legislators",
  sheriff: "Sheriffs",
  county_clerk: "County clerks",
  court_clerk: "Court clerks",
  assessor: "Assessors",
  collector: "Tax collectors",
  county_treasurer: "County treasurers",
  coroner: "Coroners",
  surveyor: "Surveyors",
  constable: "Constables",
  other_county: "Other county offices",
  mayor: "Mayors",
  city_council: "City council members",
  city_clerk: "City clerks",
  city_treasurer: "City treasurers",
  city_attorney: "City attorneys",
  other_municipal: "Other city offices",
  school_board: "School board members",
};

/** Office kinds in the order a page lists them: executive, body, the rest. */
export const OFFICE_ORDER = Object.keys(OFFICE_PLURALS) as StateOfficeKind[];

export interface OfficeSection {
  id: string;
  heading: string;
  offices: readonly StateOfficeKind[];
  /** Long sections are split into groups that open on their own. */
  groups?: readonly OfficeSection[];
}

/** Sections of a state page, below the federal delegation and governor. */
export const STATE_SECTIONS: readonly OfficeSection[] = [
  {
    id: "statewide",
    heading: "Statewide offices",
    offices: [
      "lieutenant_governor",
      "attorney_general",
      "secretary_of_state",
      "treasurer",
      "auditor",
      "other_state_executive",
    ],
  },
  {
    id: "legislature",
    heading: "State legislature",
    offices: ["state_senate", "state_house"],
    groups: [
      {
        id: "state-senate",
        heading: "State Senate",
        offices: ["state_senate"],
      },
      { id: "state-house", heading: "State House", offices: ["state_house"] },
    ],
  },
  {
    id: "courts",
    heading: "Courts and prosecutors",
    offices: [
      "supreme_court",
      "appeals_court",
      "trial_court",
      "limited_court",
      "prosecutor",
    ],
    groups: [
      {
        id: "supreme-court",
        heading: "Supreme Court",
        offices: ["supreme_court"],
      },
      {
        id: "appeals-court",
        heading: "Appeals Court",
        offices: ["appeals_court"],
      },
      {
        id: "trial-courts",
        heading: "Trial Court Judges",
        offices: ["trial_court"],
      },
      {
        id: "local-courts",
        heading: "Local Court Judges",
        offices: ["limited_court"],
      },
      { id: "prosecutors", heading: "Prosecutors", offices: ["prosecutor"] },
    ],
  },
];

/** Sections of a county, city or school district page. */
export const PLACE_SECTIONS: readonly OfficeSection[] = [
  {
    id: "leader",
    heading: "Leadership",
    offices: ["county_executive", "mayor"],
  },
  {
    id: "body",
    heading: "Governing body",
    offices: ["county_legislator", "city_council", "school_board"],
  },
  {
    id: "offices",
    heading: "Other elected offices",
    offices: [
      "sheriff",
      "county_clerk",
      "court_clerk",
      "assessor",
      "collector",
      "county_treasurer",
      "coroner",
      "surveyor",
      "other_county",
      "city_clerk",
      "city_treasurer",
      "city_attorney",
      "other_municipal",
      "prosecutor",
      "limited_court",
      "trial_court",
    ],
  },
  { id: "constables", heading: "Constables", offices: ["constable"] },
];

export const LEVEL_LABELS: Record<GovernmentLevel, string> = {
  state: "State government",
  county: "County government",
  municipal: "City or town government",
  school: "School district",
};

/** "Benton County, Arkansas"; the state alone for statewide and legislative seats. */
export function placeInState(
  place: Pick<Jurisdiction, "name" | "kind"> | undefined,
  state: string,
): string {
  const stateName = officialStateName(state) ?? state;
  return !place ||
    place.kind === "state" ||
    place.kind === "legislative_district"
    ? stateName
    : `${place.name}, ${stateName}`;
}

/** "Justice of the Peace, District 5, Benton County, Arkansas". */
export function stateOfficeLabel(
  official: Pick<StateOfficial, "title" | "seat">,
  place: Pick<Jurisdiction, "name" | "kind"> | undefined,
  state: string,
): string {
  return [official.title, official.seat, placeInState(place, state)]
    .filter(Boolean)
    .join(", ");
}

/** Natural order for "District 2" and "District 10", unnumbered seats last. */
export function compareSeatText(a: string | null, b: string | null): number {
  if (!a || !b) return Number(!a) - Number(!b);
  return a.localeCompare(b, "en", { numeric: true });
}
