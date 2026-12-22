import { LEGACY_MODEL_ALIASES, MODEL_LABELS } from "$lib/config/modelCatalog";

// Display names for IDs in run records older than the catalog. IDs with a
// provider prefix belong in shared/model_catalog.py, not here.
const ARCHIVED_MODEL_NAMES: Record<string, string> = {
  "gpt-4o": "GPT-4o",
  "gpt-4o-mini": "GPT-4o Mini",
  "gpt-4": "GPT-4",
  "gpt-4-turbo": "GPT-4 Turbo",
  "claude-sonnet-4-20250514": "Claude Sonnet 4",
  "claude-haiku-4-20250514": "Claude Haiku 4",
  "gemini-2.0-flash": "Gemini 2.0 Flash",
  "gemini-2.0-flash-lite": "Gemini 2.0 Flash Lite",
  "grok-3": "Grok 3",
  "pipeline-agent": "GPT-4o Mini",
  "pipeline-v2-agent": "GPT-4o Mini",
};

/** Display name for the model a run used; a retired ID keeps its own name, never its successor's. */
export function formatModelName(raw: string): string {
  if (!raw) return raw;
  const direct = MODEL_LABELS[raw] ?? ARCHIVED_MODEL_NAMES[raw];
  if (direct) return direct;
  const aliased = LEGACY_MODEL_ALIASES[raw];
  if (aliased && MODEL_LABELS[aliased]) return MODEL_LABELS[aliased];
  return raw;
}

function slugify(value: string): string {
  return value
    .toLowerCase()
    .replace(/[^a-z0-9]/g, "-")
    .replace(/-+/g, "-")
    .replace(/^-|-$/g, "");
}

/** Letters Unicode does not decompose. Keep in sync with scripts/generate-sitemap.mjs. */
const LETTER_FOLDS: Record<string, string> = {
  ø: "o",
  Ø: "O",
  đ: "d",
  Đ: "D",
  ð: "d",
  Ð: "D",
  æ: "ae",
  Æ: "AE",
  œ: "oe",
  Œ: "OE",
  ł: "l",
  Ł: "L",
  ß: "ss",
  þ: "th",
  Þ: "TH",
  ı: "i",
};
const LETTER_FOLD_PATTERN = /[øØđĐðÐæÆœŒłŁßþÞı]/g;

/**
 * URL slug with accents folded; a name with no Latin letters gets a stable hex
 * one. Keep in sync with scripts/generate-sitemap.mjs.
 */
export function candidateSlug(name: string): string {
  const folded = slugify(
    name
      .replace(LETTER_FOLD_PATTERN, (ch) => LETTER_FOLDS[ch] ?? ch)
      .normalize("NFD")
      .replace(/\p{M}/gu, ""),
  );
  if (folded) return folded;
  const hex = Array.from(name.trim())
    .map((ch) => ch.codePointAt(0)!.toString(16))
    .join("");
  return hex ? `c-${hex}` : "candidate";
}

/** The slug older published URLs used ("José Peña" -> "jos-pe-a"); still accepted. */
export function legacyCandidateSlug(name: string): string {
  return slugify(name);
}

/** True when `slug` addresses this candidate under the current or legacy scheme. */
export function matchesCandidateSlug(name: string, slug: string): boolean {
  return candidateSlug(name) === slug || legacyCandidateSlug(name) === slug;
}

/**
 * A win probability as a whole percent that never claims certainty: 0.996
 * must read ">99%", never "100%", and 0.004 "<1%", never "0%".
 */
export function formatWinProbability(value: number | null | undefined): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "n/a";
  if (value >= 0.995) return ">99%";
  if (value < 0.005) return "<1%";
  return `${Math.round(value * 100)}%`;
}

/** "2010 – 2020", "2010 – Present", "Until 2020", or "" when neither year is known. */
export function careerYears(entry: {
  start_year?: number | null;
  end_year?: number | null;
}): string {
  const { start_year: start, end_year: end } = entry;
  if (start) return end ? `${start} – ${end}` : `${start} – Present`;
  return end ? `Until ${end}` : "";
}
