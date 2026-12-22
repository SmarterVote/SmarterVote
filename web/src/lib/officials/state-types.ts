/**
 * State and local officials, one file per state (states/<code>.json). Mirrors
 * shared/state_officials.py. Federal officials and governors stay in
 * officials.json under the stricter contract in ./types.
 *
 * Local sources rarely publish dates or parties, so most facts here can be
 * null. Null means "not published by our sources" and must be shown that way.
 */
import type { OfficialSource } from "./types";

export type GovernmentLevel = "state" | "county" | "municipal" | "school";

export type GovernmentBranch = "executive" | "legislative" | "judicial";

/** Kind of office, the same across states. `title` has the local name. */
export type StateOfficeKind =
  | "lieutenant_governor"
  | "attorney_general"
  | "secretary_of_state"
  | "treasurer"
  | "auditor"
  | "other_state_executive"
  | "state_senate"
  | "state_house"
  | "supreme_court"
  | "appeals_court"
  | "trial_court"
  | "limited_court"
  | "prosecutor"
  | "county_executive"
  | "county_legislator"
  | "sheriff"
  | "county_clerk"
  | "court_clerk"
  | "assessor"
  | "collector"
  | "county_treasurer"
  | "coroner"
  | "surveyor"
  | "constable"
  | "other_county"
  | "mayor"
  | "city_council"
  | "city_clerk"
  | "city_treasurer"
  | "city_attorney"
  | "other_municipal"
  | "school_board";

export type JurisdictionKind =
  | "state"
  | "county"
  | "municipality"
  | "school_district"
  | "legislative_district"
  | "judicial_district";

export interface Jurisdiction {
  /** Unique in the file, e.g. "ar", "ar/benton-county", "ar/bentonville". */
  id: string;
  /** Last part of the id; used in URLs. */
  slug: string;
  name: string;
  kind: JurisdictionKind;
  /** Open Civic Data division id when known. */
  ocd_id: string | null;
  /** Counties this place lies in; empty when unknown or statewide. */
  county_ids: string[];
  population: number | null;
  website: string | null;
}

export interface StateOfficial {
  /** Unique across every officials file; "<name>-<place>-<state>". */
  slug: string;
  name: string;
  first_name: string;
  last_name: string;
  aliases: string[];
  level: GovernmentLevel;
  branch: GovernmentBranch;
  office: StateOfficeKind;
  /** Name of the office as the place uses it: "County Judge". */
  title: string;
  /** "District 5", "Ward 1, Position 2"; null when the office has one seat. */
  seat: string | null;
  /** Jurisdiction.id of the body served on. */
  jurisdiction_id: string;
  /** Null when not published; see `nonpartisan`. */
  party: string | null;
  /** True when the office is elected without party labels; null when unknown. */
  nonpartisan: boolean | null;
  in_office_since: string | null;
  term_start: string | null;
  term_end: string | null;
  /** "law" when term_end follows from statute rather than a person's record. */
  term_end_basis: "source" | "law" | null;
  /** False when appointed; null when unknown. */
  elected: boolean | null;
  image_url: string | null;
  website: string | null;
  contact_url: string | null;
  /** Government office contacts only: never a home address or personal line. */
  email: string | null;
  phone: string | null;
  address: string | null;
  /** "confirmed": the office's own site or two independent sources agree. */
  confidence: "confirmed" | "single_source";
  links: OfficialSource[];
  sources: OfficialSource[];
}

/** What we looked for and what we found, so a page can admit a gap. */
export interface OfficialsCoverage {
  jurisdiction_id: string;
  office: StateOfficeKind;
  /** Seats that should exist; null when no source says. */
  expected: number | null;
  found: number;
  vacant: number;
  status: "complete" | "partial" | "not_found" | "not_started";
  note: string | null;
}

export interface StateOfficialsFile {
  schema_version: "state_officials.v1";
  /** Two-letter code, upper case. */
  state: string;
  as_of: string;
  jurisdictions: Jurisdiction[];
  officials: StateOfficial[];
  coverage: OfficialsCoverage[];
}
