import { describe, expect, it } from "vitest";
import {
  buildSearchIndex,
  directoryCards,
  filterCards,
  filterVacancies,
  groupByState,
  vacancyLabel,
  type DirectoryFilters,
} from "./directory";
import { OFFICIALS_FIXTURE } from "./__fixtures__/officials";

const cards = directoryCards(OFFICIALS_FIXTURE.officials);
const index = buildSearchIndex(cards);
const none: DirectoryFilters = {
  query: "",
  office: null,
  state: null,
  party: null,
};
const find = (filters: Partial<DirectoryFilters>) =>
  filterCards(cards, index, { ...none, ...filters }).map((card) => card.slug);

describe("directoryCards", () => {
  it("sends only the fields a card needs", () => {
    const allowed = [
      "slug",
      "name",
      "aka",
      "party",
      "office",
      "state",
      "district",
      "image",
      "termEnd",
    ];
    for (const card of cards)
      for (const key of Object.keys(card)) expect(allowed).toContain(key);
  });

  it("lists the President first", () => {
    expect(cards[0].slug).toBe("pat-president");
  });
});

describe("filterCards", () => {
  it("returns everyone without filters", () => {
    expect(find({})).toHaveLength(cards.length);
  });

  it.each([
    [{ query: "dana" }, ["dana-example"]],
    [{ query: "alexandra" }, ["alex-sample"]],
    [{ query: "vermont" }, ["sam-senator"]],
    [{ query: "nobody" }, []],
    [{ office: "house" }, ["dana-example", "alex-sample"]],
    [{ state: "OH" }, ["gov-ohio"]],
    [{ party: "Independent" }, ["sam-senator"]],
    [{ office: "senate", party: "Republican" }, []],
  ] as Array<[Partial<DirectoryFilters>, string[]]>)(
    "%o finds %o",
    (filters, slugs) => {
      expect(find(filters)).toEqual(slugs);
    },
  );
});

describe("vacancies", () => {
  const { vacancies } = OFFICIALS_FIXTURE;

  it("follow office and state filters but not a name or party", () => {
    expect(filterVacancies(vacancies, none)).toHaveLength(1);
    expect(filterVacancies(vacancies, { ...none, state: "TX" })).toHaveLength(
      1,
    );
    expect(
      filterVacancies(vacancies, { ...none, office: "senate" }),
    ).toHaveLength(0);
    expect(filterVacancies(vacancies, { ...none, query: "a" })).toHaveLength(0);
    expect(
      filterVacancies(vacancies, { ...none, party: "Republican" }),
    ).toHaveLength(0);
  });

  it("are grouped with their state, even one with no members", () => {
    const groups = groupByState([], vacancies);
    expect(groups).toMatchObject([{ name: "Texas", cards: [] }]);
    expect(vacancyLabel(groups[0].vacancies[0])).toBe(
      "U.S. House, Texas's 18th District",
    );
  });
});
