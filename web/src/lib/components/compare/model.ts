import { CANONICAL_ISSUES, getIssueDisplayName } from "$lib/types";
import type { Candidate, CanonicalIssue, IssueStance, Race } from "$lib/types";
import {
  activeCandidates,
  hasPublicPosition,
  hasStance,
} from "$lib/utils/candidates";
import {
  candidateForecastProbability,
  cleanDisplayText,
  formatProbabilitySet,
  isUncontestedRace,
} from "$lib/utils/racePage";
import {
  collapsedPreview,
  comparePreview,
  isNoPositionStance,
} from "$lib/utils/stance";

export interface Comparison {
  /** Everyone still running, compared or not. */
  field: Candidate[];
  /** Issues where at least one compared candidate states a position. */
  positionIssues: CanonicalIssue[];
  /** Issues where a compared candidate's position has a source. */
  sourcedIssues: CanonicalIssue[];
  /** Issues we checked and found no position on from anyone compared. */
  noPositionIssues: CanonicalIssue[];
  /** False for an uncontested race: the race page has no forecast either. */
  showForecast: boolean;
  /** One per compared candidate; null when no probability is theirs alone. */
  probabilityLabels: (string | null)[];
}

/** What the desktop and phone comparisons both show, worked out once. */
export function buildComparison(
  race: Race,
  candidates: Candidate[],
): Comparison {
  const issuesWhere = (test: (stance: IssueStance | undefined) => boolean) =>
    CANONICAL_ISSUES.filter((key) =>
      candidates.some((candidate) => test(candidate.issues?.[key])),
    );
  const field = activeCandidates(race.candidates);
  const positionIssues = issuesWhere(hasPublicPosition);
  const probabilities = candidates.map((candidate) =>
    candidateForecastProbability(candidate, race.forecast, field),
  );
  // Labelled as one set, so a complete one sums to 100%.
  const labels = formatProbabilitySet(
    probabilities.filter((value): value is number => value != null),
  );
  return {
    field,
    positionIssues,
    sourcedIssues: issuesWhere(
      (stance) => hasStance(stance) && (stance?.sources?.length ?? 0) > 0,
    ),
    noPositionIssues: issuesWhere(hasStance).filter(
      (key) => !positionIssues.includes(key),
    ),
    showForecast: !!race.forecast && !isUncontestedRace(race, field.length),
    probabilityLabels: probabilities.map((value) =>
      value != null ? (labels.shift() ?? null) : null,
    ),
  };
}

export function issueNames(issues: CanonicalIssue[]): string {
  return issues.map(getIssueDisplayName).join(", ");
}

export interface StanceCell {
  /** Undefined when nothing was researched. */
  stance: IssueStance | undefined;
  text: string;
  /** Researched, but the candidate has stated no position. */
  noPosition: boolean;
}

export function stanceCell(
  candidate: Candidate,
  issue: CanonicalIssue,
): StanceCell {
  const raw = candidate.issues?.[issue];
  const stance = hasStance(raw) ? raw : undefined;
  const text = cleanDisplayText(stance?.stance);
  return { stance, text, noPosition: !!stance && isNoPositionStance(text) };
}

/**
 * Collapsed text for a cell: a hard-capped preview in dense modules (the
 * homepage), whole sentences up to `limit` characters on full pages.
 */
export function cellPreview(
  text: string,
  collapse: boolean,
  limit = 240,
): string {
  return collapse ? collapsedPreview(text) : comparePreview(text, limit);
}
