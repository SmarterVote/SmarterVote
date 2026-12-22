import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import OfficialsHome from "./OfficialsHome.svelte";
import PlaceOfficials from "./PlaceOfficials.svelte";
import StateOfficials from "./StateOfficials.svelte";
import { indexStateFile } from "$lib/officials/data.server";
import { buildLocalIndex } from "$lib/officials/localIndex";
import {
  countyPlaces,
  officialsHome,
  placePage,
  statePage,
} from "$lib/officials/pages";
import { buildSearchIndex } from "$lib/utils/searchIndex";
import { OFFICIALS_FIXTURE } from "$lib/officials/__fixtures__/officials";
import { STATE_FIXTURE } from "$lib/officials/__fixtures__/state";

const { afterNavigateCallbacks, localIndex } = vi.hoisted(() => ({
  afterNavigateCallbacks: [] as Array<(nav: { to: { url: URL } }) => void>,
  localIndex: { fail: false, wait: Promise.resolve() },
}));
vi.mock("$app/navigation", () => ({
  replaceState: vi.fn(),
  afterNavigate: (cb: (nav: { to: { url: URL } }) => void) =>
    afterNavigateCallbacks.push(cb),
}));
vi.mock("$app/stores", async () => {
  const { writable } = await import("svelte/store");
  return { page: writable({ state: {} }) };
});
vi.mock("$lib/api", () => ({
  getSearchIndex: async () =>
    buildSearchIndex([], OFFICIALS_FIXTURE.officials, true),
  getLocalSearchIndex: async () => {
    await localIndex.wait;
    if (localIndex.fail) throw new Error("offline");
    return buildLocalIndex([indexStateFile(STATE_FIXTURE)]);
  },
}));

const TODAY = "2026-12-22";
const state = indexStateFile(STATE_FIXTURE);
const text = () => document.body.textContent?.replace(/\s+/g, " ") ?? "";

beforeEach(() => {
  afterNavigateCallbacks.length = 0;
  localIndex.fail = false;
  localIndex.wait = Promise.resolve();
  sessionStorage.clear();
  vi.useFakeTimers({
    now: new Date(`${TODAY}T17:00:00Z`),
    toFake: ["Date"],
  });
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  window.history.replaceState({}, "", "/");
});

const navigate = (href: string) => {
  for (const cb of afterNavigateCallbacks)
    cb({ to: { url: new URL(href, "https://smarter.vote") } });
};

describe("OfficialsHome", () => {
  const renderHome = () =>
    render(OfficialsHome, {
      data: officialsHome(OFFICIALS_FIXTURE, [state], TODAY),
    });

  it("links every state without needing the map or scripts", () => {
    renderHome();
    expect(
      screen.getByRole("link", { name: /^Texas$/ }).getAttribute("href"),
    ).toBe("/officials/state/tx/");
    expect(screen.getByRole("link", { name: /Arkansas.*local/ })).toBeTruthy();
    expect(text()).toContain("2 members and 1 vacant seat.");
  });

  it("searches people and places of every level from the URL", async () => {
    renderHome();
    navigate("/officials/?q=elm+springs");
    const results = await screen.findByTestId("officials-results");
    await waitFor(() =>
      expect(within(results).getByText("Pat Placeholder")).toBeTruthy(),
    );
    expect(
      within(results)
        .getByRole("link", { name: /^Elm Springs Arkansas$/ })
        .getAttribute("href"),
    ).toBe("/officials/state/ar/elm-springs/");
  });

  it("does not report nobody while local names are still loading", async () => {
    let arrive = () => {};
    localIndex.wait = new Promise((resolve) => (arrive = resolve));
    renderHome();
    await fireEvent.input(screen.getByLabelText(/Search by name/), {
      target: { value: "Pat Placeholder" },
    });
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(text()).toContain("Loading…");
    expect(text()).not.toContain("No officials or places found.");
    arrive();
    expect(await screen.findByText("Pat Placeholder")).toBeTruthy();
  });

  it("admits when local names could not be searched", async () => {
    localIndex.fail = true;
    renderHome();
    await fireEvent.input(screen.getByLabelText(/Search by name/), {
      target: { value: "zzzz" },
    });
    await waitFor(() =>
      expect(text()).toContain("State and local officials could not be loaded"),
    );
  });

  it("offers the last address lookup again", async () => {
    sessionStorage.setItem(
      "smarterVote.ballot",
      JSON.stringify({ state: "Arkansas", district: "03", raceIds: ["x"] }),
    );
    renderHome();
    const link = await screen.findByRole("link", {
      name: "Arkansas, District 3",
    });
    expect(link.getAttribute("href")).toBe("/officials/state/ar/?district=03");
  });

  it("opens the roster an old filter link asked for", async () => {
    Element.prototype.scrollIntoView = vi.fn();
    renderHome();
    navigate("/officials/?office=governor");
    await waitFor(() =>
      expect(document.getElementById("governor")?.hidden).toBe(false),
    );
    expect(document.getElementById("senate")?.hidden).toBe(true);
  });

  it("warns once terms are over", async () => {
    vi.setSystemTime(new Date("2030-01-05T17:00:00Z"));
    renderHome();
    await waitFor(() => expect(screen.getByTestId("terms-ended")).toBeTruthy());
  });
});

describe("StateOfficials", () => {
  it("calls uncollected officials our gap, not an absence", () => {
    render(StateOfficials, {
      data: statePage("tx", OFFICIALS_FIXTURE, null, TODAY),
    });
    expect(text()).toContain("That is a gap in our work");
    expect(text()).toContain("18th District: vacant when we checked.");
    expect(screen.queryByTestId("your-officials")).toBeNull();
  });

  it("shows the visitor's own officials for a looked-up district", async () => {
    window.history.replaceState({}, "", "/officials/state/tx/?district=07");
    render(StateOfficials, {
      data: statePage("tx", OFFICIALS_FIXTURE, null, TODAY),
    });
    const yours = within(await screen.findByTestId("your-officials"));
    expect(yours.getByText("Pat President")).toBeTruthy();
    expect(yours.getByText("Alex Sample")).toBeTruthy();
    expect(text()).toContain("so we can’t say which of them are yours");
    // Named once: the list below leaves out the visitor's own member.
    expect(screen.getAllByText("Alex Sample")).toHaveLength(1);
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
  });

  it("says when the visitor's seat is vacant", async () => {
    window.history.replaceState({}, "", "/officials/state/tx/?district=18");
    render(StateOfficials, {
      data: statePage("tx", OFFICIALS_FIXTURE, null, TODAY),
    });
    await waitFor(() =>
      expect(text()).toContain("Your U.S. House seat was vacant"),
    );
  });

  describe("for an address in a state with local data", () => {
    const show = (query: string) => {
      window.history.replaceState({}, "", `/officials/state/ar/?${query}`);
      render(StateOfficials, {
        data: statePage("ar", OFFICIALS_FIXTURE, state, TODAY),
      });
      return screen.findByTestId("your-officials");
    };
    const elm = STATE_FIXTURE.jurisdictions.find(
      ({ slug }) => slug === "elm-county",
    )!;
    const FULL =
      "district=03&senate=2&house=9&county=elm-county&city=elm-springs&school=elm-springs-public-schools";
    const fetchMock = vi.fn();

    beforeEach(() => {
      fetchMock.mockResolvedValue(Response.json(countyPlaces(elm, state)));
      vi.stubGlobal("fetch", fetchMock);
    });
    afterEach(() => vi.unstubAllGlobals());

    it("shows every level down to the school board", async () => {
      const yours = within(await show(FULL));
      await waitFor(() =>
        expect(yours.getByText("Pat Placeholder")).toBeTruthy(),
      );
      expect(fetchMock).toHaveBeenCalledWith(
        "/officials/state/ar/elm-county/officials.json",
      );
      expect(yours.getByText("Sal Senator")).toBeTruthy();
      expect(yours.queryByText("Tess Tenth")).toBeNull();
      expect(yours.getByText("Cody County")).toBeTruthy();
      expect(yours.getByText("Sky School")).toBeTruthy();
      expect(
        yours.getAllByRole("heading", { level: 2 }).map((h) => h.textContent),
      ).toEqual([
        "President and Vice President",
        "Your members of Congress",
        "Statewide",
        "Your state legislators",
        "Your county: Elm County",
        "Your city or town: Elm Springs",
        "Your school district: Elm Springs School District",
      ]);
      expect(text()).toContain("We can’t tell which district you live in");
      expect(text()).toContain("We can’t tell which ward you live in");
      expect(text()).toContain(
        "no state representative on file for District 9",
      );
    });

    it("explains an address outside city limits", async () => {
      await show("district=03&senate=2&county=elm-county&city=none");
      expect(text()).toContain("outside city limits");
      expect(text()).toContain("not collected your school board yet");
    });

    it("links to the places when their officials do not load", async () => {
      fetchMock.mockRejectedValue(new Error("offline"));
      const yours = within(await show(FULL));
      const link = await yours.findByRole("link", {
        name: "See who serves Elm Springs",
      });
      expect(link.getAttribute("href")).toBe(
        "/officials/state/ar/elm-springs/",
      );
    });

    it("keeps working for a link with only a district", async () => {
      await show("district=03");
      expect(text()).toContain("so we can’t say which of them are yours");
      expect(fetchMock).not.toHaveBeenCalled();
    });
  });

  it("filters places and names the ones without officials", async () => {
    render(StateOfficials, {
      data: statePage("ar", OFFICIALS_FIXTURE, state, TODAY),
    });
    const filter = await screen.findByLabelText(/Find your county/);
    await fireEvent.input(filter, { target: { value: "elm s" } });
    const found = within(screen.getByTestId("places-found"));
    expect(found.getByRole("link", { name: "Elm Springs" })).toBeTruthy();
    expect(found.queryByRole("link", { name: "Elm County" })).toBeNull();
    await fireEvent.input(filter, { target: { value: "quiet" } });
    expect(text()).toContain("have not found its officials yet");
    await fireEvent.input(filter, { target: { value: "zzz" } });
    expect(text()).toContain("No place in our Arkansas list matches “zzz”");
  });
});

describe("PlaceOfficials", () => {
  const county = STATE_FIXTURE.jurisdictions.find(
    ({ slug }) => slug === "elm-county",
  )!;

  it("lists officials with callable numbers and gathers the gaps", () => {
    render(PlaceOfficials, { data: placePage(county, state, TODAY) });
    expect(
      screen
        .getByRole("link", { name: "Call Cody County, 479-555-0101" })
        .getAttribute("href"),
    ).toBe("tel:+14795550101");
    expect(
      screen.getByRole("heading", { name: "Not listed here yet" }),
    ).toBeTruthy();
    expect(text()).toContain("Constables. We have not collected these yet.");
    expect(screen.queryByTestId("terms-ended")).toBeNull();
  });

  it("warns after the year-end turnover", async () => {
    vi.setSystemTime(new Date("2027-01-05T17:00:00Z"));
    render(PlaceOfficials, { data: placePage(county, state, TODAY) });
    await waitFor(() =>
      expect(screen.getByTestId("terms-ended").textContent).toMatch(
        /All the terms listed here have\s+ended/,
      ),
    );
  });
});
