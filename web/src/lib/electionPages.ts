/**
 * The last election's pages. No election is under way, so the header gives
 * them one link and ElectionNav connects them to each other.
 */
export const ELECTION_LINKS = [
  { href: "/results/", label: "Results" },
  { href: "/elections/", label: "Candidate guides" },
  { href: "/my-ballot/", label: "My ballot" },
  { href: "/forecast/", label: "Forecast" },
] as const;

/** True on those pages, and on the race and candidate pages under them. */
export function isElectionPath(pathname: string): boolean {
  return (
    pathname.startsWith("/races/") ||
    ELECTION_LINKS.some(({ href }) => pathname.startsWith(href))
  );
}
