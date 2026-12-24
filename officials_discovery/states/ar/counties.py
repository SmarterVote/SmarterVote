"""County officials of all 75 counties, from the Association of Arkansas Counties.

One person can hold two county posts under one title, such as "Sheriff and
Collector". That is one record, under the first post in ``ORDER`` and with the
joint title; the other post's coverage row expects nobody and says why.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from officials_discovery.model import Context, Entry, Place, Roster, SourceProblem
from officials_discovery.privacy import is_box, names_public_building, office_address, office_phone
from officials_discovery.states.ar.courts import county_id
from officials_discovery.text import clean_name, is_vacant, lines_of, same_person, source
from shared.state_officials import StateOfficeKind as K

URL = "https://www.arcounties.org/counties/{}/"

COUNTIES = (
    "Arkansas|Ashley|Baxter|Benton|Boone|Bradley|Calhoun|Carroll|Chicot|Clark|Clay|Cleburne|Cleveland|Columbia|Conway|"
    "Craighead|Crawford|Crittenden|Cross|Dallas|Desha|Drew|Faulkner|Franklin|Fulton|Garland|Grant|Greene|Hempstead|"
    "Hot Spring|Howard|Independence|Izard|Jackson|Jefferson|Johnson|Lafayette|Lawrence|Lee|Lincoln|Little River|Logan|"
    "Lonoke|Madison|Marion|Miller|Mississippi|Monroe|Montgomery|Nevada|Newton|Ouachita|Perry|Phillips|Pike|Poinsett|"
    "Polk|Pope|Prairie|Pulaski|Randolph|St. Francis|Saline|Scott|Searcy|Sebastian|Sevier|Sharp|Stone|Union|Van Buren|"
    "Washington|White|Woodruff|Yell"
).split("|")

#: The Association's page leaves this one out. 2020 census.
POPULATION = {"Crawford": 60_133}

#: Posts in the order that decides which one a joint record is filed under.
ORDER = {
    K.COUNTY_EXECUTIVE: "County Judge",
    K.SHERIFF: "Sheriff",
    K.COUNTY_CLERK: "County Clerk",
    K.COURT_CLERK: "Circuit Clerk",
    K.ASSESSOR: "Assessor",
    K.COUNTY_TREASURER: "Treasurer",
    K.COLLECTOR: "Collector",
    K.CORONER: "Coroner",
    K.SURVEYOR: "Surveyor",
}
#: Posts often held part time from home, so a listed number or address may be private.
PART_TIME = {K.CORONER, K.SURVEYOR}
_POSTS = (
    (r"circuit clerk|circuit court clerk", K.COURT_CLERK),
    (r"county clerk|county\s*/\s*circuit", K.COUNTY_CLERK),
    (r"judge", K.COUNTY_EXECUTIVE),
    (r"sheriff", K.SHERIFF),
    (r"assessor", K.ASSESSOR),
    (r"treasurer", K.COUNTY_TREASURER),
    (r"collector", K.COLLECTOR),
    (r"coroner", K.CORONER),
    (r"surveyor", K.SURVEYOR),
)
_PHONE = re.compile(r"\(?\d{3}\)?[\s.-]*\d{3}[\s.-]*\d{4}")


def quorum_court_size(population: int) -> int:
    """Ark. Code 14-14-402: districts by population at the last federal census."""
    return (
        next(seats for limit, seats in ((20_000, 9), (50_000, 11), (200_000, 13)) if population < limit)
        if population < 200_000
        else 15
    )


def _posts(heading: str) -> List[K]:
    return [office for pattern, office in _POSTS if re.search(pattern, heading, re.I)]


def _street_key(address: str) -> str:
    """A street address without suite, town or punctuation, to see which offices share a building."""
    street = re.split(r",|\b(?:suite|ste|room|rm|box|#)\b", address.lower())[0]
    street = re.sub(r"\b(street|avenue|road|drive|highway|north|south|east|west)\b", lambda m: m[0][:2], street)
    street = re.sub(r"\b(st|ave|rd|dr|hwy|n|s|e|w)\b\.?", lambda m: m[0][:2], street)
    return re.sub(r"[^a-z0-9]+", " ", street).strip()


def _other_county(url: str, county: str) -> bool:
    """One county's page links to another county's site."""
    host = (urlsplit(url).hostname or "").replace("-", "")
    names = {re.sub(r"[^a-z]", "", name.lower()) for name in COUNTIES}
    return re.sub(r"[^a-z]", "", county.lower()) not in host and any(f"{name}county" in host for name in names)


def _split_names(text: str) -> List[str]:
    """ "A B, C D Jr. and E F": commas separate people, except before a suffix."""
    text = re.sub(r",\s*(?=(?:Jr|Sr|II|III|IV)\b)", " ", text)
    return [
        part.strip(" .") if not re.search(r"\b(?:Jr|Sr)\.$", part.strip()) else part.strip()
        for part in re.split(r",|;|\s+and\s+|\s*&\s*", text)
        if part.strip(" .")
    ]


def parse(page: str, county: str, context: Context) -> Tuple[Place, Roster]:
    start = page.find("add-isotope")
    end = page.find("<sidebar", start)
    if start < 0 or end < 0:
        raise SourceProblem(f"arcounties.org: unexpected layout for {county}")
    url = URL.format(re.sub(r"[^a-z]+", "-", county.lower().replace(".", "")))
    place = county_id(county)
    listed = source(f"Association of Arkansas Counties: {county} County", url)
    roster = Roster()

    people: List[Tuple[List[K], str, List[str]]] = []
    justices: List[str] = []
    for paragraph in re.findall(r"<p\b[^>]*>(.*?)</p>", page[start:end], re.S):
        lines = lines_of(paragraph)
        while lines:
            heading, lines = lines[0], lines[1:]
            if re.search(r"justices? of the peace", heading, re.I):
                justices += _split_names(", ".join(lines))
                break
            posts = _posts(heading)
            if not posts:
                break
            following = next(
                (i for i, line in enumerate(lines) if i > 0 and _posts(line) and not re.search(r"\d|:|phone|fax", line, re.I)),
                len(lines),
            )
            if lines:
                people.append((posts, lines[0], lines[1:following]))
            lines = lines[following:]

    intro = page[:start] + page[start : page.find("County Judge", start)]
    census = re.search(r"population of [^<]{3,40}? (?:is|was|are) ([\d,]{4,})", intro)
    population = int(census[1].replace(",", "")) if census else POPULATION.get(county)
    main = {re.sub(r"\D", "", number) for number in _PHONE.findall(re.sub(r"<[^>]+>", " ", intro))}
    website = re.search(r'<h3>.*?href="(https?://[^"]+)"', intro, re.S)

    # A building that several elected officers share is a public one.
    streets = Counter(
        _street_key(line.split(":", 1)[1])
        for posts, _, lines in people
        if not set(posts) & PART_TIME
        for line in lines
        if re.search(r"address\s*:", line, re.I)
    )
    # The courthouse, printed above the first officer.
    streets.update({_street_key(line): 2 for line in lines_of(intro[-1500:]) if re.match(r"\d+ \S", line) and len(line) < 60})
    numbers = {
        re.sub(r"\D", "", n)
        for posts, _, lines in people
        if not set(posts) & PART_TIME
        for line in lines
        for n in _PHONE.findall(line)
    }

    held: List[Tuple[List[K], str, List[str]]] = []
    for posts, name, lines in people:
        if is_vacant(name):
            for post in posts:
                roster.vacant((place, post))
                roster.expected[place, post] = 1
            continue
        same = next(
            (i for i, (_, other, _) in enumerate(held) if same_person(name, other) and clean_name(name) == clean_name(other)),
            None,
        )
        if same is None:
            held.append((list(posts), name, lines))
        else:
            held[same] = (held[same][0] + [post for post in posts if post not in held[same][0]], name, held[same][2])
    for posts, name, lines in held:
        posts = sorted(posts, key=list(ORDER).index)
        phone = next(
            (n for line in lines if not re.search(r"fax|cell|home|mobile", line, re.I) for n in _PHONE.findall(line)), None
        )
        address = next((line.split(":", 1)[1] for line in lines if re.search(r"address\s*:", line, re.I)), None)
        part_time = bool(set(posts) & PART_TIME)
        shared = bool(address) and not is_box(address or "") and streets[_street_key(address or "")] >= (1 if part_time else 2)
        at_office = (
            not part_time or shared or names_public_building(address or "") or re.sub(r"\D", "", phone or "") in numbers | main
        )
        if address and not re.search(r"\b7\d{4}\b", address):
            address = None
        roster.entries.append(
            Entry(
                place=place,
                office=posts[0],
                name=clean_name(name),
                title=" and ".join(ORDER[post] for post in posts),
                phone=office_phone(phone, context.report, is_office=at_office),
                address=office_address(_tidy_address(address), context.report, is_office=shared),
                link=listed,
                source=listed,
            )
        )
        roster.expected[place, posts[0]] = 1
        for post in posts[1:]:
            roster.expected[place, post] = 0
            roster.remarks[
                place, post
            ] = f"Not a separate post here: the {ORDER[posts[0]].lower()} also serves as {ORDER[post].lower()}."

    seats = (place, K.COUNTY_LEGISLATOR)
    for name in justices:
        if is_vacant(name):
            roster.vacant(seats)
        else:
            roster.entries.append(Entry(place, K.COUNTY_LEGISLATOR, clean_name(name), link=listed, source=listed))
    if population:
        roster.expected[seats] = quorum_court_size(population)
    for office in ORDER:
        if (place, office) not in roster.expected:
            roster.remarks[place, office] = "The Association of Arkansas Counties lists nobody for this post."
    return (
        Place(
            place,
            f"{county} County",
            "county",
            f"ocd-division/country:us/state:ar/county:{re.sub(r'[^a-z]+', '_', county.lower().replace('.', ''))}",
            population=population,
            website=website[1].rstrip("/") if website and not _other_county(website[1], county) else None,
        ),
        roster,
    )


def _tidy_address(address: Optional[str]) -> Optional[str]:
    if not address:
        return None
    address = re.sub(r",?\s*(?:AR\s*)?,?\s*(7\d{4}(?:-\d{4})?)\s*$", r", AR \1", address.strip())
    return re.sub(r"\s+,", ",", address)


async def load(context: Context) -> Roster:
    combined = Roster()
    missing: List[str] = []
    for county in COUNTIES:
        slug = re.sub(r"[^a-z]+", "-", county.lower().replace(".", ""))
        place, roster = parse(await context.fetch.get(URL.format(slug)), county, context)
        combined.places.append(place)
        combined.entries += roster.entries
        for target, values in (
            (combined.expected, roster.expected),
            (combined.vacancies, roster.vacancies),
            (combined.remarks, roster.remarks),
        ):
            target.update(values)  # type: ignore[attr-defined]
        if not roster.entries:
            missing.append(county)
    if missing:
        raise SourceProblem(f"arcounties.org: nobody listed for {', '.join(missing)}")
    return combined
