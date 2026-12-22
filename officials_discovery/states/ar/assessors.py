"""The 75 county assessors, from the state's Assessment Coordination Division."""

from __future__ import annotations

from officials_discovery.model import Context, Entry, Roster, SourceProblem
from officials_discovery.states.ar.counties import COUNTIES, county_id
from officials_discovery.text import clean_name, source, table_rows, text_of
from shared.state_officials import StateOfficeKind as K

URL = "https://www.dfa.arkansas.gov/office/arkansas-assessment-coordination-division/county-officials/"


def parse(page: str) -> Roster:
    listed = source("Arkansas Assessment Coordination Division: county assessors", URL)
    entries = []
    for cells in table_rows(page):
        county, name, *_ = [text_of(cell) for cell in cells] + ["", ""]
        if county in COUNTIES and name:
            entries.append(Entry(place=county_id(county), office=K.ASSESSOR, name=clean_name(name), source=listed))
    if len(entries) < 70:
        raise SourceProblem(f"dfa.arkansas.gov: only {len(entries)} county assessors found")
    return Roster(entries)


async def load(context: Context) -> Roster:
    return parse(await context.fetch.get(URL))
