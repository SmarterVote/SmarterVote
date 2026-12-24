import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { get } from "svelte/store";
import type { Race } from "$lib/types";

const h = vi.hoisted(() => ({
  getRace: vi.fn(),
  getDraftRace: vi.fn(),
  goto: vi.fn(),
}));
vi.mock("$lib/api", () => ({
  getRace: h.getRace,
  getDraftRace: h.getDraftRace,
}));
vi.mock("$app/navigation", () => ({ goto: h.goto }));

import { createRaceLoader, focusHashTarget } from "./raceLoader";

const race = (id: string, title = id) => ({ id, title }) as Race;
const url = (path: string) => new URL(path, "https://smarter.vote");

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => (resolve = done));
  return { promise, resolve };
}

beforeEach(() => {
  h.getRace.mockReset();
  h.getDraftRace.mockReset();
  h.goto.mockReset().mockResolvedValue(undefined);
});

describe("createRaceLoader", () => {
  it("shows an embedded race without fetching", async () => {
    const embedded = race("a");
    const loader = createRaceLoader(embedded);
    await loader.sync("a", url("/races/a/"), embedded);
    expect(get(loader)).toEqual({
      race: embedded,
      status: "ready",
      isDraft: false,
    });
    expect(h.getRace).not.toHaveBeenCalled();
  });

  it("follows new embedded data for the same race", async () => {
    const loader = createRaceLoader(race("a"));
    await loader.sync("a", url("/races/a/"), race("a"));
    const newer = race("a", "newer");
    await loader.sync("a", url("/races/a/#polls"), newer);
    expect(get(loader).race).toBe(newer);
  });

  it("ignores a late response for the previous race", async () => {
    const slow = deferred<Race>();
    h.getRace.mockImplementation((slug: string) =>
      slug === "a" ? slow.promise : Promise.resolve(race("b")),
    );
    const loader = createRaceLoader();
    const first = loader.sync("a", url("/races/a/"));
    await loader.sync("b", url("/races/b/"));
    slow.resolve(race("a"));
    await first;
    expect(get(loader).race?.id).toBe("b");
  });

  it("never leaves the previous race on screen while the next one loads", async () => {
    const slow = deferred<Race>();
    h.getRace.mockReturnValue(slow.promise);
    const loader = createRaceLoader(race("a"));
    await loader.sync("a", url("/races/a/"), race("a"));
    const pending = loader.sync("b", url("/races/b/"), race("a"));
    expect(get(loader)).toMatchObject({ race: null, status: "loading" });
    slow.resolve(race("b"));
    await pending;
    expect(get(loader)).toMatchObject({ status: "ready" });
  });

  it("previews a draft over the embedded race", async () => {
    h.getDraftRace.mockResolvedValue(race("a", "draft"));
    const loader = createRaceLoader(race("a"));
    await loader.sync("a", url("/races/a/?draft=true"), race("a"));
    expect(get(loader)).toMatchObject({
      race: { title: "draft" },
      isDraft: true,
    });
  });

  it("falls back once when a draft fails, keeping the rest of the URL", async () => {
    h.getDraftRace.mockRejectedValue(new Error("401"));
    h.getRace.mockResolvedValue(race("a", "published"));
    const loader = createRaceLoader();
    const draftUrl = url("/races/a/compare/?candidates=x&draft=true#top");
    await loader.sync("a", draftUrl);
    await loader.sync("a", draftUrl);
    expect(h.getDraftRace).toHaveBeenCalledTimes(1);
    expect(h.getRace).toHaveBeenCalledTimes(1);
    expect(h.goto).toHaveBeenCalledTimes(1);
    expect(h.goto).toHaveBeenCalledWith(
      "/races/a/compare/?candidates=x#top",
      expect.objectContaining({ replaceState: true }),
    );
    expect(get(loader)).toMatchObject({
      race: { title: "published" },
      status: "ready",
      isDraft: false,
    });
  });

  it.each([
    ["Static data request failed: 404", "not-found"],
    ["Static data request failed: 503", "error"],
  ])("fetches once and reports %s as %s", async (message, status) => {
    h.getRace.mockRejectedValue(new Error(message));
    const loader = createRaceLoader();
    await loader.sync("a", url("/races/a/"));
    expect(h.getRace).toHaveBeenCalledTimes(1);
    expect(get(loader)).toEqual({ race: null, status, isDraft: false });
  });
});

describe("focusHashTarget", () => {
  afterEach(() => {
    window.location.hash = "";
    document.body.innerHTML = "";
  });

  it("focuses the linked section", () => {
    document.body.innerHTML = '<section id="polls" tabindex="-1"></section>';
    window.location.hash = "#polls";
    focusHashTarget();
    expect(document.activeElement?.id).toBe("polls");
  });

  it("ignores a malformed hash", () => {
    window.location.hash = "#%E0%A4%A";
    expect(focusHashTarget).not.toThrow();
  });
});
