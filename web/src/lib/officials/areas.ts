/**
 * The districts and places an address is in, as the address lookup names them.
 * They travel in the results link so it can be reloaded and shared; the address
 * never does. Safe in client code.
 */
import type { PlaceTuple } from "./pages";
import { candidateSlug } from "$lib/utils/format";

export interface LocalAreas {
  /** State legislative district numbers: "30". */
  senate: string | null;
  house: string | null;
  county: string | null;
  /** Null when the lookup did not say; OUTSIDE_CITY when it is in none. */
  city: string | null;
  /** Usually one; some places have an elementary and a secondary district. */
  schools: string[];
}

export const OUTSIDE_CITY = "none";
const SAFE_ID = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;

/** The parts of the races-api lookup response read here; all may be missing. */
export interface AreasResponse {
  county?: unknown;
  place?: unknown;
  school_districts?: unknown;
  state_senate_district?: unknown;
  state_house_district?: unknown;
}

function areaId(entry: unknown, field: "name" | "basename"): string | null {
  const value = (entry as Record<string, unknown> | null | undefined)?.[field];
  return typeof value === "string" && value.trim()
    ? candidateSlug(value)
    : null;
}

/** Null from an API that knows only the congressional district. */
export function areasFromResponse(body: AreasResponse): LocalAreas | null {
  const county = areaId(body.county, "name");
  if (!county) return null;
  return {
    senate: areaId(body.state_senate_district, "basename"),
    house: areaId(body.state_house_district, "basename"),
    county,
    city: body.place === null ? OUTSIDE_CITY : areaId(body.place, "basename"),
    schools: (Array.isArray(body.school_districts) ? body.school_districts : [])
      .map((entry) => areaId(entry, "name"))
      .filter((id) => id !== null),
  };
}

export function areasQuery(district: string, areas?: LocalAreas | null) {
  const params = new URLSearchParams({ district });
  for (const key of ["senate", "house", "county", "city"] as const)
    if (areas?.[key]) params.set(key, areas[key]);
  for (const school of areas?.schools ?? []) params.append("school", school);
  return params.toString();
}

/** Null when the link has only a congressional district. */
export function areasFromQuery(params: URLSearchParams): LocalAreas | null {
  const read = (key: string) =>
    params.getAll(key).filter((id) => id.length <= 80 && SAFE_ID.test(id));
  const [county] = read("county");
  if (!county) return null;
  return {
    senate: read("senate")[0] ?? null,
    house: read("house")[0] ?? null,
    county,
    city: read("city")[0] ?? null,
    schools: read("school"),
  };
}

/** "la-grange" and "lagrange", "X Public Schools" and "X School District". */
function placeKey(slug: string): string {
  return slug
    .replace(/(-consolidated)?-(school-district|public-schools|schools)$/, "")
    .replaceAll("-", "");
}

/** The place an id means, or null when none or several fit. */
export function matchPlace(
  places: readonly PlaceTuple[],
  id: string,
): PlaceTuple | null {
  const exact = places.find(([slug]) => slug === id);
  if (exact) return exact;
  const alike = places.filter(([slug]) => placeKey(slug) === placeKey(id));
  return alike.length === 1 ? alike[0] : null;
}
