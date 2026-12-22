/** Public URL helpers for official pages. No data imports: safe in client code. */

export const OFFICIALS_PATH = "/officials/";

/** Canonical path of one official's profile, with the site's trailing slash. */
export function officialPath(slug: string): string {
  return `${OFFICIALS_PATH}${encodeURIComponent(slug)}/`;
}
