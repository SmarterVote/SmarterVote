import { describe, expect, it } from "vitest";
import { indexStateFile } from "./data.server";
import { buildLocalIndex } from "./localIndex";
import { mergePeople, prepareLocalIndex, searchLocal } from "./localSearch";
import { STATE_FIXTURE } from "./__fixtures__/state";

const index = buildLocalIndex([indexStateFile(STATE_FIXTURE)]);
const prepared = prepareLocalIndex(JSON.parse(JSON.stringify(index)));
const people = (query: string) =>
  searchLocal(prepared, query, 20).people.map((person) => person.name);
const places = (query: string) =>
  searchLocal(prepared, query, 20).places.map((place) => place.href);

describe("local search", () => {
  it("rebuilds every profile link from the compact file", () => {
    expect(prepared.people.map((person) => person.href)).toEqual(
      STATE_FIXTURE.officials.map(({ slug }) => `/officials/${slug}/`),
    );
  });

  it("finds people by name, alias, and office with place", () => {
    expect(people("tess")).toEqual(["Tess Tenth"]);
    expect(people("cleo montgomery")).toEqual([
      "Cleopatra Montgomery-Featherstonehaugh",
    ]);
    expect(people("mayor elm springs")).toEqual(["Pat Placeholder"]);
  });

  it("finds places by their own name, exact names first", () => {
    expect(places("elm springs")[0]).toBe("/officials/state/ar/elm-springs/");
    expect(places("arkansas")).toEqual(["/officials/state/ar/"]);
    expect(places("quiet corner")).toEqual([]);
  });

  it("still offers states without the file, and nothing for no query", () => {
    const empty = prepareLocalIndex(null);
    expect(searchLocal(empty, "texas").places.map((p) => p.name)).toEqual([
      "Texas",
    ]);
    expect(searchLocal(prepared, " ")).toEqual({ people: [], places: [] });
  });

  it("leaves a district code to members of Congress", () => {
    expect(searchLocal(prepared, "AR-02")).toEqual({ people: [], places: [] });
  });

  it("ranks both levels together, federal first among equals", () => {
    const hit = (name: string, score: number) => ({
      name,
      label: "",
      href: `/${name}`,
      score,
    });
    expect(
      mergePeople(
        [hit("a", 1), hit("b", 5)],
        [hit("c", 5), hit("d", 9)],
        3,
      ).map((person) => person.name),
    ).toEqual(["d", "b", "c"]);
  });
});
