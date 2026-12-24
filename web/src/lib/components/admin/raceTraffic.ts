import { safeDecode } from "$lib/utils/url";

/** Pageviews per race, summed over its race, candidate and compare pages. */
export function pageviewsByRace(
  pages: { name: string; pageviews: number }[],
): Map<string, number> {
  const totals = new Map<string, number>();
  for (const page of pages) {
    const match = page.name.match(/^\/races\/([^/?#]+)/);
    if (!match) continue;
    const raceId = safeDecode(match[1]);
    totals.set(raceId, (totals.get(raceId) ?? 0) + page.pageviews);
  }
  return totals;
}
