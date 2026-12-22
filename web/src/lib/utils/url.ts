export function isExternalUrl(value: unknown): value is string {
  if (typeof value !== "string") return false;
  const trimmed = value.trim();
  if (!/^https?:\/\//i.test(trimmed)) return false;
  try {
    const url = new URL(trimmed);
    return (
      (url.protocol === "http:" || url.protocol === "https:") &&
      !/\s/.test(trimmed)
    );
  } catch {
    return false;
  }
}

/** Hostname without a leading "www.", or `fallback` when `value` is not a URL. */
export function hostname(value: string, fallback: string): string {
  try {
    return new URL(value).hostname.replace(/^www\./, "");
  } catch {
    return fallback;
  }
}

/** `decodeURIComponent` that returns a malformed escape ("%E0%A4%A") as written. */
export function safeDecode(value: string): string {
  try {
    return decodeURIComponent(value);
  } catch {
    return value;
  }
}
