/** Public URL helpers for official pages. No data imports: safe in client code. */

export const OFFICIALS_PATH = "/officials/";

/** Canonical path of one official's profile, with the site's trailing slash. */
export function officialPath(slug: string): string {
  return `${OFFICIALS_PATH}${encodeURIComponent(slug)}/`;
}

/** "/officials/state/ar/". Accepts either case of the postal code. */
export function statePath(code: string): string {
  return `${OFFICIALS_PATH}state/${encodeURIComponent(code.toLowerCase())}/`;
}

/** "/officials/state/ar/benton-county/". */
export function placePath(code: string, place: string): string {
  return `${statePath(code)}${encodeURIComponent(place)}/`;
}

/** Officials of a county and every place in it, for the address results. */
export function countyFilePath(code: string, county: string): string {
  return `${placePath(code, county)}officials.json`;
}

/**
 * True for profiles, state pages and place pages. The build ships those as one
 * HTML file each, without the `__data.json` SvelteKit's client router needs
 * (scripts/officials-build.mjs), so they are always opened as documents.
 */
export function isDocumentOnlyPath(pathname: string): boolean {
  return pathname.startsWith(OFFICIALS_PATH) && pathname !== OFFICIALS_PATH;
}

/** Attributes for a link to a document-only page. */
export function documentLink(href: string): {
  href: string;
  "data-sveltekit-reload": "";
} {
  return { href, "data-sveltekit-reload": "" };
}
