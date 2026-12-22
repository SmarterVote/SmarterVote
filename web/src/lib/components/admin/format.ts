export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/** A timestamp in the viewer's locale, or "-" when there is none. */
export function formatDate(
  value: string | null | undefined,
  options: Intl.DateTimeFormatOptions,
): string {
  return value ? new Date(value).toLocaleString(undefined, options) : "-";
}

export function timeAgo(iso: string): string {
  if (!iso) return "";
  const diff = Date.now() - new Date(iso).getTime();
  if (diff < 90000) return "just now";
  if (diff < 3600000) return `${Math.floor(diff / 60000)}m ago`;
  if (diff < 86400000) return `${Math.floor(diff / 3600000)}h ago`;
  return `${Math.floor(diff / 86400000)}d ago`;
}

export function formatMs(ms?: number): string {
  if (!ms) return "";
  if (ms < 60000) return `${Math.round(ms / 1000)}s`;
  const totalSeconds = Math.round(ms / 1000);
  const m = Math.floor(totalSeconds / 60);
  const s = totalSeconds % 60;
  return s ? `${m}m ${s}s` : `${m}m`;
}

export function formatUsd(n: number | null | undefined) {
  if (typeof n !== "number" || !Number.isFinite(n)) return "-";
  return n < 0.001 ? "<$0.001" : `$${n.toFixed(4)}`;
}

export function formatExactUsd(n: number | null | undefined) {
  if (typeof n !== "number" || !Number.isFinite(n)) return "-";
  return `$${n.toFixed(6)}`;
}

export function formatTokens(n?: number): string {
  if (n === undefined || n === null) return "-";
  if (n < 1000) return String(n);
  return `${(n / 1000).toFixed(1)}k`;
}

export function shortModel(m: string): string {
  if (!m) return "";
  return m.replace(/^openai\/|^google\/|^anthropic\//, "");
}
