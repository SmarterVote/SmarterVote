/** Canonical bucket for a free-text party label; every helper here goes through it. */
export type PartyKey = "dem" | "rep" | "ind" | "grn" | "lib" | "other";

/**
 * Labels that mean "no party", matched exactly: "American Independent Party"
 * is a party, not a set of independents.
 */
const INDEPENDENT_LABELS = new Set([
  "i",
  "ind",
  "independent",
  "independents",
  "unaffiliated",
  "no party preference",
  "no party affiliation",
  "no political party",
  "no party",
  "npp",
  "npa",
  "nonpartisan",
  "non-partisan",
]);

export function partyKey(party: string | null | undefined): PartyKey {
  const p = (party || "").toLowerCase().trim().replace(/\s+/g, " ");
  if (!p) return "other";
  if (p.includes("democrat") || p === "d" || p === "dem" || p === "dfl")
    return "dem";
  if (p.includes("republican") || p === "r" || p === "rep" || p === "gop")
    return "rep";
  const bare = p.replace(/\s+party$/, "");
  if (INDEPENDENT_LABELS.has(p) || INDEPENDENT_LABELS.has(bare)) return "ind";
  if (p.includes("green") || p === "g") return "grn";
  if (p.includes("libertarian") || p === "l") return "lib";
  return "other";
}

const ABBR: Record<PartyKey, string | null> = {
  dem: "D",
  rep: "R",
  ind: "I",
  grn: "G",
  lib: "L",
  other: null,
};

const MINOR_WORDS = new Set(["for", "and", "of", "the", "&"]);

/** Abbreviated party label (D, R, I, L, G, etc.). */
export function partyAbbr(party: string | undefined): string {
  if (!party) return "?";
  const known = ABBR[partyKey(party)];
  if (known) return known;
  // Unrecognised parties must not collapse to a letter that reads as a known
  // party ("Legal Marijuana Now" -> "L" looks Libertarian, "Reform" -> "R"
  // looks Republican). Use word initials, or the first three letters.
  const words = party
    .trim()
    .split(/[\s-]+/)
    .filter((word) => word && !MINOR_WORDS.has(word.toLowerCase()));
  if (words.length > 1)
    return words
      .slice(0, 3)
      .map((word) => word[0].toUpperCase())
      .join("");
  const word = words[0] ?? party.trim();
  return word.charAt(0).toUpperCase() + word.slice(1, 3).toLowerCase();
}

/** "Name (D)", or just the name when no party is given. */
export function nameWithParty(
  name: string,
  party: string | null | undefined,
): string {
  return party ? `${name} (${partyAbbr(party)})` : name;
}

const BADGE_CLASS: Record<PartyKey, string> = {
  dem: "bg-blue-100 dark:bg-blue-950/70 text-blue-800 dark:text-blue-200 border border-blue-200/60 dark:border-blue-800/60",
  rep: "bg-red-100 dark:bg-red-950/70 text-red-800 dark:text-red-200 border border-red-200/60 dark:border-red-800/60",
  ind: "bg-purple-100 dark:bg-purple-950/70 text-purple-800 dark:text-purple-200 border border-purple-200/60 dark:border-purple-800/60",
  grn: "bg-emerald-100 dark:bg-emerald-950/70 text-emerald-800 dark:text-emerald-200 border border-emerald-200/60 dark:border-emerald-800/60",
  lib: "bg-amber-100 dark:bg-amber-950/70 text-amber-900 dark:text-amber-200 border border-amber-200/60 dark:border-amber-800/60",
  other:
    "bg-gray-100 dark:bg-gray-800 text-gray-700 dark:text-gray-300 border border-stroke/50",
};

/** Tailwind badge classes for a party pill (bg + text, light & dark). */
export function partyBadgeClass(party: string | undefined): string {
  if (!party) return BADGE_CLASS.other;
  return BADGE_CLASS[partyKey(party)];
}

const RING_CLASS: Record<PartyKey, string> = {
  dem: "ring-blue-500",
  rep: "ring-red-500",
  ind: "ring-purple-500",
  grn: "ring-green-500",
  lib: "ring-yellow-500",
  other: "ring-gray-400",
};

/** Tailwind ring color for avatar borders. */
export function partyRing(party: string | null | undefined): string {
  // An absent party is not the same as an unrecognised one: nothing is claimed,
  // so the avatar stays lighter than a party we simply have no colour for.
  if (!party) return "ring-gray-300";
  return RING_CLASS[partyKey(party)];
}

const BAR_CLASS: Record<PartyKey, string> = {
  dem: "bg-blue-600 dark:bg-blue-500",
  rep: "bg-red-600 dark:bg-red-500",
  ind: "bg-purple-500",
  grn: "bg-emerald-500",
  lib: "bg-amber-500",
  other: "bg-slate-500",
};

/** Tailwind fill for a vote-share bar. */
export function partyBarClass(party: string | null | undefined): string {
  return party ? BAR_CLASS[partyKey(party)] : BAR_CLASS.other;
}
