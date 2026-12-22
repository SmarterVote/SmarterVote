import type {
  Candidate,
  IssueStance,
  Race,
  RaceSummary,
  Source,
} from "$lib/types";
import { classifyOffice, type OfficeKind } from "./office";
import { toDirectoryRaceSummaries } from "./publicRaceSummaries";

const NATIONAL_OFFICES = new Set<OfficeKind>([
  "president",
  "senate",
  "house",
  "governor",
  "lieutenant_governor",
]);

// Editorial order for the homepage. Keep this list explicit so publishing or
// refreshing another race does not unexpectedly change the featured section.
export const featuredHomepageRaceIds = [
  "tx-senate-2026",
  "me-senate-2026",
  "nv-governor-2026",
  "co-house-08-2026",
  "ia-senate-2026",
] as const;

/** Federal and governor races: the contests every state's directory covers. */
export function nationalElectionRaces(races: RaceSummary[]): RaceSummary[] {
  return races.filter((race) =>
    NATIONAL_OFFICES.has(classifyOffice(race.office)),
  );
}

/** National races trimmed to the fields the directory and ballot pages use. */
export function directoryRaces(races: RaceSummary[]): RaceSummary[] {
  return toDirectoryRaceSummaries(nationalElectionRaces(races));
}

/** Source fields a comparison cell's source link renders. */
function compactSource(source: Source): Source {
  return {
    url: source.url,
    title: source.title,
    type: source.type,
    ...(source.is_official_campaign !== undefined
      ? { is_official_campaign: source.is_official_campaign }
      : {}),
  } as Source;
}

function compactStance(stance: IssueStance): IssueStance {
  return {
    issue: stance.issue,
    stance: stance.stance,
    confidence: stance.confidence,
    sources: (stance.sources ?? []).map(compactSource),
  };
}

function compactCandidate(candidate: Candidate): Candidate {
  return {
    name: candidate.name,
    party: candidate.party,
    incumbent: candidate.incumbent,
    withdrawn: candidate.withdrawn,
    image_url: candidate.image_url,
    summary: candidate.summary,
    website: candidate.website,
    issues: Object.fromEntries(
      Object.entries(candidate.issues ?? {}).map(([key, stance]) => [
        key,
        stance ? compactStance(stance) : stance,
      ]),
    ),
    career_history: candidate.career_history,
    education: candidate.education,
    donor_summary: candidate.donor_summary,
    donor_source_url: candidate.donor_source_url,
    voting_summary: candidate.voting_summary,
    voting_source_url: candidate.voting_source_url,
  } as Candidate;
}

/** A featured race cut to what the homepage comparison renders, to keep the page small. */
export function toFeaturedComparisonRace(race: Race): Race {
  const forecast = race.forecast;
  return {
    id: race.id,
    title: race.title,
    office: race.office,
    jurisdiction: race.jurisdiction,
    state: race.state,
    district: race.district,
    election_date: race.election_date,
    updated_utc: race.updated_utc,
    contest_stage: race.contest_stage,
    validation_grade: race.validation_grade,
    ...(forecast
      ? {
          forecast: {
            predicted_winner_name: forecast.predicted_winner_name,
            predicted_winner_party: forecast.predicted_winner_party,
            win_probability: forecast.win_probability,
            party_probabilities: forecast.party_probabilities,
            rating: forecast.rating,
          },
        }
      : {}),
    // The result the build saw, so a race called before the deploy shows its
    // winner on first paint; the browser's live copy replaces it when newer.
    ...(race.result
      ? {
          result: {
            status: race.result.status,
            winner_name: race.result.winner_name ?? null,
            winner_party: race.result.winner_party ?? null,
            called_at: race.result.called_at ?? null,
            pct_reporting: race.result.pct_reporting ?? null,
            as_of: race.result.as_of,
            candidates: (race.result.candidates ?? []).map((row) => ({
              name: row.name,
              party: row.party,
              votes: row.votes,
              pct: row.pct,
            })),
            sources: [],
          },
        }
      : {}),
    candidates: (race.candidates ?? []).map(compactCandidate),
  } as Race;
}
