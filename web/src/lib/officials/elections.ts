/** When an office is next elected, from its regular cycle. */
import type { OfficialSource } from "./types";

export interface OfficeElection {
  /** "Two terms in a row, then a break"; null when we have not confirmed it. */
  limit: string | null;
  /** Any regular election year, and the years between them; null when unknown. */
  cycle: { year: number; every: number } | null;
  /** Held on the November general election day, so the month can be named. */
  november: boolean;
  /** Shown in place of a date we have not confirmed. */
  note: string | null;
  sources: OfficialSource[];
}

/** Tuesday after the first Monday in November, as YYYY-MM-DD. */
export function generalElectionDay(year: number): string {
  const weekday = new Date(Date.UTC(year, 10, 1)).getUTCDay();
  const day = 2 + ((8 - weekday) % 7);
  return `${year}-11-${String(day).padStart(2, "0")}`;
}

/** The first election in the cycle that is today or later. */
export function nextElectionYear(
  cycle: { year: number; every: number },
  today: string,
): number {
  const now = Number(today.slice(0, 4));
  let year =
    cycle.year + Math.ceil((now - cycle.year) / cycle.every) * cycle.every;
  if (generalElectionDay(year) < today) year += cycle.every;
  return year;
}

/** Longest gap between a November election and the winners taking office. */
const HANDOVER_DAYS = 75;

/** True between an election and the start of the term it filled. */
function awaitingNewTerm(
  cycle: { year: number; every: number },
  term: { term_start: string | null; term_end: string | null },
  today: string,
): boolean {
  const voted = generalElectionDay(
    nextElectionYear(cycle, today) - cycle.every,
  );
  const days = (Date.parse(today) - Date.parse(voted)) / 86_400_000;
  return (
    days <= HANDOVER_DAYS &&
    !(term.term_start && term.term_start > voted) &&
    !(term.term_end && term.term_end < today)
  );
}

/** "November 2028", "2030", or the reason there is no date. */
export function nextElectionText(
  election: OfficeElection,
  term: { term_start: string | null; term_end: string | null },
  today: string,
): string | null {
  if (!election.cycle) return election.note;
  const year = nextElectionYear(election.cycle, today);
  if (!election.november) return String(year);
  return awaitingNewTerm(election.cycle, term, today)
    ? `November ${year}. Voters filled the next term in November ${year - election.cycle.every}.`
    : `November ${year}`;
}
