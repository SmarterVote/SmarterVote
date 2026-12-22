import { cleanup, render } from "@testing-library/svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Official } from "$lib/officials/types";

const h = vi.hoisted(() => ({
  officials: [] as unknown[],
  loadPrerenderSummaries: vi.fn(),
}));

vi.mock("$app/environment", () => ({ browser: true, dev: false }));
vi.mock("$app/navigation", () => ({ goto: vi.fn(), replaceState: vi.fn() }));
vi.mock("$app/stores", async () => {
  const { readable } = await import("svelte/store");
  return {
    page: readable({
      params: { slug: "ga-senate-2026", candidate: "jane-doe" },
      url: new URL("https://smarter.vote/races/ga-senate-2026/jane-doe/"),
    }),
  };
});
vi.mock("$lib/api", () => ({ getRace: vi.fn(), getDraftRace: vi.fn() }));

const race = {
  id: "ga-senate-2026",
  title: "Georgia U.S. Senate",
  office: "U.S. Senate",
  state: "Georgia",
  jurisdiction: "Georgia",
  election_date: "2026-11-03",
  updated_utc: "2026-09-01T00:00:00Z",
  candidates: [
    { name: "Jane Doe", party: "Democratic", incumbent: true, issues: {} },
    { name: "John Roe", party: "Republican", incumbent: false, issues: {} },
  ],
};

vi.mock("$lib/prerenderData", () => ({
  candidateEntries: vi.fn(),
  loadPrerenderRace: async () => race,
  loadPrerenderSummaries: h.loadPrerenderSummaries,
}));
vi.mock("$lib/officials/data.server", () => ({
  loadOfficials: () => ({ officials: h.officials }),
  getOfficial: (slug: string) =>
    h.officials.find((entry) => (entry as Official).slug === slug) ?? null,
}));

const senator = {
  slug: "jane-doe",
  name: "Jane Doe",
  first_name: "Jane",
  last_name: "Doe",
  aliases: [],
  party: "Democratic",
  office: "us_senate",
  state: "GA",
  district: null,
};

async function load(candidate: string) {
  const page = await import("./+page.server");
  return (await page.load({
    params: { slug: race.id, candidate },
    fetch,
  } as never)) as {
    prerenderedRace: unknown;
    currentOffice: { label: string; href: string } | null;
  };
}

// Compiling the whole page on first import can pass 5s under a parallel run.
vi.setConfig({ testTimeout: 30_000 });

// Before the load tests: their vi.resetModules() would give the page a second
// Svelte runtime.
describe("current office link", () => {
  afterEach(cleanup);

  it("renders only when there is a match", async () => {
    const Page = (await import("./+page.svelte")).default;
    const matched = render(Page, {
      props: {
        data: {
          prerenderedRace: race as never,
          currentOffice: {
            label: "U.S. Senator, Georgia",
            href: "/officials/jane-doe/",
          },
        },
      },
    });
    const link = matched.getByRole("link", { name: "View official profile" });
    expect(link.getAttribute("href")).toBe("/officials/jane-doe/");
    expect(link.parentElement?.textContent).toContain(
      "Current office: U.S. Senator, Georgia.",
    );
    cleanup();

    const other = render(Page, {
      props: {
        data: { prerenderedRace: race as never, currentOffice: null },
      },
    });
    expect(other.queryByText(/Current office/)).toBeNull();
  });
});

describe("current office on a candidate page", () => {
  beforeEach(() => {
    vi.resetModules();
    h.officials = [senator];
    h.loadPrerenderSummaries.mockReset().mockResolvedValue([race]);
  });
  afterEach(cleanup);

  it("links the sitting official and nobody else in the race", async () => {
    expect((await load("jane-doe")).currentOffice).toEqual({
      label: "U.S. Senator, Georgia",
      href: "/officials/jane-doe/",
    });
    expect((await load("john-roe")).currentOffice).toBeNull();
    // One parse for the whole build, not one per candidate page.
    expect(h.loadPrerenderSummaries).toHaveBeenCalledTimes(1);
  });

  it("does nothing while the officials file is empty", async () => {
    h.officials = [];
    const data = await load("jane-doe");
    expect(data.currentOffice).toBeNull();
    expect(data.prerenderedRace).not.toBeNull();
    expect(h.loadPrerenderSummaries).not.toHaveBeenCalled();
  });

  it("keeps the race when the summaries cannot be read", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    h.loadPrerenderSummaries.mockRejectedValue(new Error("offline"));
    const data = await load("jane-doe");
    expect(data.currentOffice).toBeNull();
    expect(data.prerenderedRace).not.toBeNull();
  });
});
