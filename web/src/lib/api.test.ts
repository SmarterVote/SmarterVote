import { afterEach, beforeEach, describe, it, expect, vi } from "vitest";
import { getDraftRace, getRace, getRaceSummaries } from "./api";
import { SEARCH_INDEX_VERSION } from "./utils/searchIndex";

describe("API Fallback Functionality", () => {
  beforeEach(() => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
  });

  afterEach(() => {
    vi.unstubAllEnvs();
    vi.restoreAllMocks();
  });

  it("should return live data when static file is available", async () => {
    const mockFetch = vi.fn().mockResolvedValue({
      ok: true,
      json: () =>
        Promise.resolve({
          id: "test-race",
          title: "Live Data Race",
          candidates: [],
        }),
    });

    const result = await getRace("test-race", mockFetch);

    expect(result.title).toBe("Live Data Race");
    expect(mockFetch).toHaveBeenCalledWith("/test-race.json");
  });

  it("should fallback to sample data when API fails", async () => {
    const mockFetch = vi.fn().mockRejectedValue(new Error("Network error"));

    const result = await getRace("mo-senate-2024", mockFetch, true);

    expect(result.id).toBe("mo-senate-2024");
    expect(result.title).toBe("Missouri U.S. Senate Race 2024");
    expect(result.jurisdiction).toBe("Missouri");
  });

  it("uses static race data only when VITE_PUBLIC_DATA_URL is configured", async () => {
    vi.stubEnv("VITE_PUBLIC_DATA_URL", "https://static.example/races");
    const mockFetch = vi.fn().mockResolvedValueOnce({
      ok: true,
      json: () => Promise.resolve({ id: "test-race", candidates: [] }),
    });

    const result = await getRace("test-race", mockFetch, false);

    expect(result.id).toBe("test-race");
    expect(mockFetch).toHaveBeenNthCalledWith(
      1,
      "https://static.example/races/test-race.json",
    );
  });

  it("throws when static summaries are unavailable in GCS mode", async () => {
    vi.stubEnv("VITE_PUBLIC_DATA_URL", "https://static.example/races");
    const mockFetch = vi.fn().mockResolvedValueOnce({ ok: false, status: 404 });

    await expect(getRaceSummaries(mockFetch, false)).rejects.toThrow(/404/);
  });

  it("shares one cached summaries request with the page loaders", async () => {
    vi.resetModules();
    const api = await import("./api");
    const prerender = await import("./prerenderData");
    const mockFetch = vi.fn().mockResolvedValue({
      ok: true,
      json: () => Promise.resolve([{ id: "a", candidates: [] }]),
    });

    const fromPage = await prerender.fetchPublishedRaceSummaries(mockFetch);
    const fromHeader = await api.getRaceSummaries(mockFetch, false);

    expect(fromHeader).toBe(fromPage);
    expect(mockFetch).toHaveBeenCalledTimes(1);
  });

  it("fetches draft races through the lazily loaded auth fetcher", async () => {
    const fetchWithAuth = vi.fn().mockResolvedValue({
      ok: true,
      json: () => Promise.resolve({ id: "draft-race", candidates: [] }),
    });
    vi.doMock("$lib/stores/apiStore", () => ({ fetchWithAuth }));
    try {
      const result = await getDraftRace("draft-race");
      expect(result.id).toBe("draft-race");
      expect(fetchWithAuth.mock.calls[0][0]).toContain(
        "/api/races/draft-race/data?draft=true",
      );
    } finally {
      vi.doUnmock("$lib/stores/apiStore");
    }
  });

  it("keeps the public fetch module free of static auth imports", async () => {
    const { default: source } = await import("./api.ts?raw");
    expect(source).not.toMatch(/^import[^;]*(\$lib\/auth|apiStore|auth0)/m);
    expect(source).not.toMatch(/^import[^;]*sampleData/m);
  });

  it("should not show generic sample data for unknown race IDs", async () => {
    const mockFetch = vi.fn().mockRejectedValue(new Error("Network error"));

    await expect(getRace("unknown-race", mockFetch, true)).rejects.toThrow(
      "Network error",
    );
  });

  it("should throw error when fallback is disabled", async () => {
    const mockFetch = vi.fn().mockRejectedValue(new Error("Network error"));

    await expect(getRace("test-race", mockFetch, false)).rejects.toThrow(
      "Network error",
    );
  });
});

// Each test gets a fresh module graph so prerenderData's summaries cache does
// not leak between cases.
async function freshApi() {
  vi.resetModules();
  return import("./api");
}

const okJson = (body: unknown) => ({
  ok: true,
  json: () => Promise.resolve(body),
});

const summary = {
  id: "tx-senate-2026",
  title: "Texas Senate",
  office: "U.S. Senate",
  election_date: "2026-11-03",
  updated_utc: "2026-07-01T00:00:00Z",
  candidates: [{ name: "Alex Example", incumbent: false }],
};

describe("api.ts error and fallback branches", () => {
  beforeEach(() => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
  });
  afterEach(() => {
    vi.restoreAllMocks();
    vi.doUnmock("$lib/stores/apiStore");
  });

  it("rejects a non-ok race response with its status", async () => {
    const { getRace } = await freshApi();
    const fetchFn = vi.fn().mockResolvedValue({ ok: false, status: 503 });
    await expect(getRace("x", fetchFn, false)).rejects.toThrow(/503/);
  });

  it("builds summaries from sample races when the fallback is enabled", async () => {
    const { getRaceSummaries } = await freshApi();
    const fetchFn = vi.fn().mockRejectedValue(new Error("offline"));
    const summaries = await getRaceSummaries(fetchFn, true);
    const mo = summaries.find((race) => race.id === "mo-senate-2024");
    expect(mo?.candidates.length).toBeGreaterThan(0);
    expect(Object.keys(mo?.candidates[0] ?? {})).toEqual([
      "name",
      "party",
      "incumbent",
      "image_url",
    ]);
  });

  it("returns a valid prebuilt search index without loading summaries", async () => {
    const { getSearchIndex } = await freshApi();
    const index = {
      v: SEARCH_INDEX_VERSION,
      races: [{ i: "tx-senate-2026" }],
    };
    const fetchFn = vi.fn().mockResolvedValue(okJson(index));
    await expect(getSearchIndex(fetchFn)).resolves.toEqual(index);
    expect(fetchFn).toHaveBeenCalledTimes(1);
    expect(fetchFn).toHaveBeenCalledWith("/search-index.json");
  });

  it.each([
    ["a stale index version", okJson({ v: -1, races: [{}] })],
    ["an empty index", okJson({ v: SEARCH_INDEX_VERSION, races: [] })],
    ["a missing index file", { ok: false, status: 404 }],
  ])("rebuilds the search index from summaries for %s", async (_, first) => {
    const { getSearchIndex } = await freshApi();
    const fetchFn = vi
      .fn()
      .mockResolvedValueOnce(first)
      .mockResolvedValueOnce(okJson([summary]));
    const index = await getSearchIndex(fetchFn);
    expect(index.v).toBe(SEARCH_INDEX_VERSION);
    expect(index.races).toHaveLength(1);
    expect(fetchFn).toHaveBeenLastCalledWith("/summaries.json");
  });

  it("rebuilds the search index when its request throws", async () => {
    const { getSearchIndex } = await freshApi();
    const fetchFn = vi
      .fn()
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce(okJson([summary]));
    expect((await getSearchIndex(fetchFn)).races).toHaveLength(1);
  });

  it("rejects a failed draft request with its status", async () => {
    const fetchWithAuth = vi.fn().mockResolvedValue({ ok: false, status: 403 });
    vi.doMock("$lib/stores/apiStore", () => ({ fetchWithAuth }));
    const { getDraftRace } = await freshApi();
    await expect(getDraftRace("x y")).rejects.toThrow(/403/);
    expect(fetchWithAuth.mock.calls[0][0]).toContain("/api/races/x%20y/data");
  });
});
