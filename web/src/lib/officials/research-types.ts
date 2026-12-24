/**
 * Issue research on a sitting official, written by the officials pipeline and
 * published to officials/<slug>.json. Mirrors shared/official_research.py.
 * Works for every level: a county assessor is researched on fewer issues than
 * a senator, and the ones left out are listed rather than silently missing.
 */
import type {
  AgentReview,
  CanonicalIssue,
  IssueStance,
  Source,
  ValidationGrade,
} from "$lib/types";

/** One documented act in office: a vote, order, budget, ruling or program. */
export interface OfficialAction {
  title: string;
  description: string;
  date: string | null;
  issue: CanonicalIssue | null;
  sources: Source[];
}

export interface OfficialResearchDocument {
  schema_version: "official_research.v1";
  /** Slug of the official, and the file name. */
  slug: string;
  /** Name and office the research was written about, checked against the page. */
  name: string;
  office_label: string;
  updated_utc: string;
  summary: string;
  summary_sources: Source[];
  issues: Partial<Record<CanonicalIssue, IssueStance>>;
  /** Canonical issues outside this office's powers, so not researched. */
  issues_not_applicable: CanonicalIssue[];
  actions: OfficialAction[];
  reviews: AgentReview[];
  validation_grade: ValidationGrade | null;
}
