import type { Official, OfficialTerm } from "./types";
import { formatPollDate } from "$lib/utils/racePage";

const LONG_DATE = { month: "long", day: "numeric", year: "numeric" } as const;
const DAY_MS = 86_400_000;
/** Gap that still counts as unbroken service (January 3 is sometimes January 4–6). */
const CONTINUOUS_GAP_DAYS = 10;

/** "January 3, 2027" for "2027-01-03", never shifted by the reader's time zone. */
export function formatOfficialDate(value: string | null | undefined): string {
  return formatPollDate(value, LONG_DATE);
}

/** Today's calendar date in Washington, D.C., as YYYY-MM-DD. */
export function todayIso(now: Date = new Date()): string {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: "America/New_York",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(now);
}

/** True once the listed term is over: the day after `term_end`, not on it. */
export function hasTermEnded(
  termEnd: string | null | undefined,
  today: string,
): boolean {
  return !!termEnd && termEnd < today;
}

/** Days a record with no end date is taken at face value after being read. */
const UNDATED_TERM_DAYS = 14;

/**
 * True when no end date is known (every governor, today) and the record is old
 * enough that someone else may have taken office without the page knowing.
 */
export function isUndatedTermStale(
  termEnd: string | null | undefined,
  asOf: string,
  today: string,
): boolean {
  return !termEnd && dayNumber(today) - dayNumber(asOf) > UNDATED_TERM_DAYS;
}

function dayNumber(iso: string): number {
  return Date.parse(`${iso}T00:00:00Z`) / DAY_MS;
}

/** One line of service history: unbroken terms in the same seat and party. */
export interface ServicePeriod {
  office: OfficialTerm["office"];
  state: string | null;
  district: number | null;
  party: string;
  start: string;
  end: string | null;
  terms: number;
}

/** Service history, newest first, with back-to-back terms in one seat merged. */
export function servicePeriods(
  terms: readonly OfficialTerm[],
): ServicePeriod[] {
  const periods: ServicePeriod[] = [];
  for (const term of terms) {
    const last = periods.at(-1);
    if (
      last &&
      last.end &&
      last.office === term.office &&
      last.state === term.state &&
      last.district === term.district &&
      last.party === term.party &&
      dayNumber(term.start) - dayNumber(last.end) <= CONTINUOUS_GAP_DAYS
    ) {
      last.end = term.end;
      last.terms += 1;
    } else {
      periods.push({
        office: term.office,
        state: term.state,
        district: term.district,
        party: term.party,
        start: term.start,
        end: term.end,
        terms: 1,
      });
    }
  }
  return periods.reverse();
}

/**
 * "January 3, 2021 – present", "January 3, 2013 – January 3, 2023". A period
 * is only "present" while its end date has not passed; one with no end date is
 * "present" only when `current` says it is the term being served.
 */
export function periodDates(
  period: Pick<ServicePeriod, "start" | "end">,
  today: string,
  current = false,
): string {
  const start = formatOfficialDate(period.start);
  if (period.end && (hasTermEnded(period.end, today) || !current))
    return `${start} – ${formatOfficialDate(period.end)}`;
  return current ? `${start} – present` : `From ${start}`;
}

/**
 * How someone who was not elected to the current term took office, or null when
 * they were elected or the source does not say. A Senate vacancy can only be
 * filled by appointment; the sources do not separate the two routes elsewhere.
 */
export function entryNote(
  official: Pick<Official, "elected" | "office">,
): string | null {
  if (official.elected !== false) return null;
  if (official.office === "us_senate")
    return "Appointed to the current term, not elected to it";
  return "Took office by succession or appointment, not by election";
}

/** tel: link for a U.S. number, keeping an extension; null without a number. */
export function phoneHref(phone: string | null | undefined): string | null {
  const [main, extension] = (phone ?? "").split(/\s*(?:ext\.?|x)\s*/i);
  const digits = main.replace(/\D/g, "").replace(/^1(?=\d{10}$)/, "");
  if (digits.length !== 10) return null;
  const ext = extension?.replace(/\D/g, "");
  return `tel:+1${digits}${ext ? `,${ext}` : ""}`;
}

/**
 * One line on where the term stands: "In office since January 3, 2021. Term
 * ends January 3, 2027." Says so when our sources give no end date.
 */
export function termStatus(
  official: {
    in_office_since: string | null;
    term_start: string | null;
    term_end: string | null;
    term_end_basis: "source" | "law" | null;
  },
  asOf: string,
  today: string,
): string {
  const { term_end: end } = official;
  const since = official.in_office_since ?? official.term_start;
  if (hasTermEnded(end, today))
    return `Listed term ended ${formatOfficialDate(end)}.`;
  const uncertain = isUndatedTermStale(end, asOf, today);
  const parts = [
    since
      ? `${uncertain ? "Took office" : "In office since"} ${formatOfficialDate(since)}.`
      : "",
    end
      ? official.term_end_basis === "law"
        ? `By law, the term ends ${formatOfficialDate(end)}.`
        : `Term ends ${formatOfficialDate(end)}.`
      : since
        ? "Our sources do not say when the term ends."
        : "Our sources do not publish term dates for this office.",
  ];
  return parts.filter(Boolean).join(" ");
}
