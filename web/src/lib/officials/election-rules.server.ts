/**
 * Term limits and election cycles by office, each from the law that sets them.
 * Where no source settles a seat's year, the rule says so instead of guessing.
 */
import arBallots from "./ballots/ar.json";
import type { OfficeElection } from "./elections";
import type {
  Jurisdiction,
  StateOfficeKind,
  StateOfficial,
} from "./state-types";
import type { Official, OfficialSource } from "./types";

const link = (title: string, url: string): OfficialSource => ({ title, url });
const every = (years: number, year: number) => ({ year, every: years });
const NO_LIMIT = "None";

// ---------------------------------------------------------------------------
// Federal offices and governors
// ---------------------------------------------------------------------------

const CONSTITUTION = "https://www.archives.gov/founding-docs";
const GOVERNOR_LIMITS = link(
  "Ballotpedia: States with gubernatorial term limits",
  "https://ballotpedia.org/States_with_gubernatorial_term_limits",
);
const TERRITORY_LIMITS = link(
  "Wikipedia: Term limits in the United States",
  "https://en.wikipedia.org/wiki/Term_limits_in_the_United_States",
);
const TERRITORIES = ["AS", "GU", "MP", "PR", "VI"];

const IN_A_ROW = "Two terms in a row, then a break";
const LIFETIME = "Two terms in a lifetime";
const GOVERNORS: Record<string, string> = {
  ...from(
    "AL AK AZ CO FL GA HI KS KY LA ME MD NE NJ NM NC OH PA RI SC SD TN WV AS GU VI",
    IN_A_ROW,
  ),
  ...from("AR CA DE MI MS MO NV ND OK MP", LIFETIME),
  ...from("CT ID IL IA MA MN NH NY TX UT VT WA WI PR", NO_LIMIT),
  ...from("IN OR", "Eight years in any 12"),
  ...from("MT WY", "Eight years in any 16"),
  VA: "One term in a row",
};
/** Governors not elected with the 2026 midterms and every four years after. */
const GOVERNOR_CYCLES: Record<string, { year: number; every: number }> = {
  ...from("NH VT", every(2, 2026)),
  ...from("KY LA MS", every(4, 2027)),
  ...from("DE IN MO MT NC ND UT WA WV AS PR", every(4, 2028)),
  ...from("NJ VA", every(4, 2029)),
};

function from<T>(codes: string, value: T): Record<string, T> {
  return Object.fromEntries(codes.split(" ").map((code) => [code, value]));
}

export function federalElection(official: Official): OfficeElection {
  const november = { november: true, note: null };
  switch (official.office) {
    case "president":
      return {
        ...november,
        limit: "Can be elected twice",
        cycle: every(4, 2028),
        sources: [
          link(
            "U.S. Constitution, 22nd Amendment",
            `${CONSTITUTION}/amendments-11-27`,
          ),
        ],
      };
    case "vice_president":
      return {
        ...november,
        limit: NO_LIMIT,
        cycle: every(4, 2028),
        sources: [
          link(
            "U.S. Constitution, Article II",
            `${CONSTITUTION}/constitution-transcript`,
          ),
        ],
      };
    case "us_senate":
    case "us_house": {
      const senate = official.office === "us_senate";
      const commissioner = !senate && official.state === "PR";
      return {
        ...november,
        limit: NO_LIMIT,
        // A Senate term ends in the January after the seat's election.
        cycle: senate
          ? official.term_end
            ? every(6, Number(official.term_end.slice(0, 4)) - 1)
            : null
          : commissioner
            ? every(4, 2028)
            : every(2, 2026),
        sources: [
          commissioner
            ? link(
                "48 U.S.C. 891: Resident Commissioner",
                "https://codes.findlaw.com/us/title-48-territories-and-insular-possessions/48-usc-sect-891/",
              )
            : link(
                "U.S. Constitution, Article I",
                `${CONSTITUTION}/constitution-transcript`,
              ),
        ],
      };
    }
    case "governor": {
      const state = official.state ?? "";
      return {
        // Louisiana votes in October.
        november: state !== "LA",
        note: null,
        limit: GOVERNORS[state] ?? null,
        cycle: GOVERNOR_CYCLES[state] ?? every(4, 2026),
        sources: [
          TERRITORIES.includes(state) ? TERRITORY_LIMITS : GOVERNOR_LIMITS,
        ],
      };
    }
  }
}

// ---------------------------------------------------------------------------
// Arkansas
// ---------------------------------------------------------------------------

const FINDLAW = "https://codes.findlaw.com/ar";
const arCode = (section: string, about: string, title: string) =>
  link(
    `Ark. Code ${section}: ${about}`,
    `${FINDLAW}/${title}/ar-code-sect-${section}/`,
  );
const LOCAL = "title-14-local-government";
const AMENDMENT_80 = `${FINDLAW}/arkansas-constitution-of-1874/ar-const-amend-80-sect`;
const EXECUTIVE = link(
  "Arkansas Constitution, Amendment 73: executive officers",
  `${FINDLAW}/arkansas-constitution-of-1874/ar-const-amend-73-sect-1/`,
);
const LEGISLATURE = link(
  "Arkansas Constitution: legislative terms and limits",
  "https://50constitutions.org/ar/constitution/section-id-84251",
);
const JUDGES = link(
  "Arkansas Constitution, Amendment 80: judges' terms",
  `${AMENDMENT_80}-16/`,
);
const COUNTY = arCode("14-14-1302", "county officers' terms", LOCAL);
const RESULTS_2022 = link(
  "Arkansas Secretary of State: 2022 general election",
  "https://arkansas.tally-enr.com/#election=1844",
);
const RESULTS_2024 = link(
  "Arkansas Secretary of State: 2024 general election",
  "https://arkansas.tally-enr.com/#election=1846",
);

const STATE_LAW_NONE = "None set by state law";
/** First-class cities at least this large follow their own section of the law. */
const LARGE_CITY = 50_000;

/** The section for a city of this size: larger, first class, second class or town. */
const cityLaw = (population: number) =>
  population >= LARGE_CITY
    ? arCode("14-43-303", "elections in larger cities", LOCAL)
    : arCode(
        population >= 2_500
          ? "14-43-305"
          : population >= 500
            ? "14-44-105"
            : "14-45-104",
        "mayors' terms",
        LOCAL,
      );

const judge = (years: string): OfficeElection => ({
  limit: STATE_LAW_NONE,
  cycle: null,
  november: false,
  note: `Date not confirmed; terms are ${years} years`,
  sources: [JUDGES],
});
const statewide: OfficeElection = {
  limit: LIFETIME,
  cycle: every(4, 2026),
  november: true,
  note: null,
  sources: [EXECUTIVE],
};
const countyOffice: OfficeElection = {
  limit: STATE_LAW_NONE,
  cycle: every(4, 2026),
  november: true,
  note: null,
  sources: [COUNTY],
};

const ARKANSAS: Partial<Record<StateOfficeKind, OfficeElection>> = {
  lieutenant_governor: statewide,
  attorney_general: statewide,
  secretary_of_state: statewide,
  treasurer: statewide,
  auditor: statewide,
  other_state_executive: statewide,
  supreme_court: judge("eight"),
  appeals_court: judge("eight"),
  trial_court: judge("six"),
  limited_court: judge("four"),
  prosecutor: {
    limit: STATE_LAW_NONE,
    cycle: every(4, 2026),
    // Decided on primary day, with any runoff in November.
    november: false,
    note: null,
    sources: [
      link(
        "Arkansas Constitution, Amendment 80: prosecuting attorneys",
        `${AMENDMENT_80}-20/`,
      ),
      arCode("7-10-102", "nonpartisan elections", "title-7-elections"),
    ],
  },
  county_executive: countyOffice,
  sheriff: countyOffice,
  county_clerk: countyOffice,
  court_clerk: countyOffice,
  assessor: countyOffice,
  collector: countyOffice,
  county_treasurer: countyOffice,
  coroner: countyOffice,
  surveyor: countyOffice,
  county_legislator: { ...countyOffice, cycle: every(2, 2026) },
  school_board: {
    limit: STATE_LAW_NONE,
    cycle: null,
    november: false,
    note: "Date not confirmed; each district sets terms of three to five years",
    sources: [
      arCode("6-13-608", "school directors' terms", "title-6-education"),
    ],
  },
};

/** Small-city clerks, treasurers and attorneys: the law varies and we have not settled it. */
const UNCONFIRMED: OfficeElection = {
  limit: "Not confirmed yet",
  cycle: null,
  november: false,
  note: "Date not confirmed",
  sources: [],
};

const LEGISLATIVE_LIMIT =
  "12 years in a row, then a four-year break; 16 years in all if first elected before 2021";

export function stateElection(
  official: StateOfficial,
  state: string,
  place: Pick<Jurisdiction, "id" | "population"> | undefined,
): OfficeElection | null {
  if (state !== "AR") return null;
  const { office } = official;
  const large = (place?.population ?? 0) >= LARGE_CITY;
  if (office === "state_senate" || office === "state_house") {
    const district = Number(/\d+/.exec(official.seat ?? "")?.[0]);
    const in2024 = arBallots.state_senate_2024.includes(district);
    const known = office === "state_house" || district > 0;
    return {
      limit: LEGISLATIVE_LIMIT,
      cycle: !known
        ? null
        : office === "state_house"
          ? every(2, 2026)
          : every(4, in2024 ? 2024 : 2026),
      november: true,
      note: known ? null : "Date not confirmed",
      sources:
        office === "state_senate" ? [LEGISLATURE, RESULTS_2024] : [LEGISLATURE],
    };
  }
  if (office === "mayor" || (office === "city_clerk" && large)) {
    const years: Record<string, number> = arBallots[office];
    const year = years[place?.id ?? ""];
    return {
      limit: STATE_LAW_NONE,
      cycle: year ? every(4, year) : null,
      november: true,
      note: "Date not confirmed; terms are four years",
      sources: [
        // Little Rock and Fort Smith keep a cycle of their own.
        ...(large && year === 2022 ? [] : [cityLaw(place?.population ?? 0)]),
        ...(year ? [year === 2024 ? RESULTS_2024 : RESULTS_2022] : []),
      ],
    };
  }
  if (office === "city_council") {
    // A term the city itself lists as ending on December 31 was filled that November.
    const end = official.term_end?.endsWith("-12-31")
      ? Number(official.term_end.slice(0, 4))
      : null;
    return {
      limit: STATE_LAW_NONE,
      cycle: end ? every(4, end) : null,
      november: true,
      note: large
        ? "Date not confirmed; terms are four years"
        : "Date not confirmed; terms are two or four years, by city",
      sources: [
        large
          ? cityLaw(LARGE_CITY)
          : arCode("14-43-312", "council members' terms", LOCAL),
      ],
    };
  }
  return ARKANSAS[office] ?? UNCONFIRMED;
}
