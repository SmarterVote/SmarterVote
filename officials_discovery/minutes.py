"""``python -m officials_discovery.minutes ar/fayetteville``: download a council's minutes for the researcher.

One download serves every member, and the votes in it never appear in web
search. Only the city's published text is kept, in ``data/officials/minutes``.
"""

from __future__ import annotations

import argparse
import asyncio
import html
import re
import sys
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping

from officials_discovery.fetch import USER_AGENT
from officials_discovery.model import SourceProblem
from pipeline_client.agent.officials.minutes import Meeting, load_meetings, save_meetings

PAUSE_SECONDS = 0.3


@dataclass(frozen=True)
class Laserfiche:
    """A Laserfiche WebLink archive with one folder of minutes per year."""

    base: str
    repo: str
    folders: Mapping[int, int]
    #: The letterhead repeated on every page, which would otherwise cut sentences in two.
    header: str

    def clean(self, text: str) -> str:
        return " ".join(re.sub(self.header, " ", " ".join(text.split())).replace("\u2019", "'").split())

    def page_url(self, document: int) -> str:
        return f"{self.base}/DocView.aspx?id={document}&dbid=0&repo={self.repo}"


#: Add the new year's folder each January: open it in the archive and copy the id from its address.
ARCHIVES: Dict[str, Laserfiche] = {
    "ar/fayetteville": Laserfiche(
        "https://documents.fayetteville-ar.gov/WebLink",
        "COF",
        {2026: 12177693, 2025: 11170405, 2024: 10290786, 2023: 9542501, 2022: 8939358, 2021: 8248399},
        r"113 West Mountain Fayetteville.{0,140}?City Council Meeting Minutes \w+ \d+, \d{4} Page \d+ of \d+",
    )
}


async def _post(client: Any, archive: Laserfiche, service: str, body: Dict[str, Any]) -> Any:
    await asyncio.sleep(PAUSE_SECONDS)
    response = await client.post(f"{archive.base}/{service}", json={"repoName": archive.repo, **body})
    if response.status_code != 200:
        raise SourceProblem(f"{service}: HTTP {response.status_code}")
    return response.json()["data"]


async def _meeting(client: Any, archive: Laserfiche, date: str, document: int) -> Meeting:
    info = await _post(client, archive, "DocumentService.aspx/GetBasicDocumentInfo", {"entryId": document})
    pages: List[str] = []
    for number in range(1, info["pageCount"] + 1):
        page = await _post(
            client,
            archive,
            "DocumentService.aspx/GetTextHtmlForPage",
            {"documentId": document, "pageNum": number, "showAnn": False, "searchUuid": ""},
        )
        pages.append(html.unescape(re.sub(r"<[^>]+>", "", page["text"])))
    return Meeting(date=date, url=archive.page_url(document), text=archive.clean(" ".join(pages)))


async def download(place_id: str, since: int) -> List[Meeting]:
    """Every meeting since *since*, keeping what an earlier download already has."""
    import httpx

    archive = ARCHIVES[place_id]
    known = {meeting.url: meeting for meeting in load_meetings(place_id)}
    async with httpx.AsyncClient(headers={"User-Agent": USER_AGENT}, follow_redirects=True, timeout=60) as client:
        # The archive hands out its session cookie only on a page view.
        first_folder = next(iter(archive.folders.values()))
        await client.get(f"{archive.base}/Browse.aspx?id={first_folder}&dbid=0&repo={archive.repo}")
        for year, folder in archive.folders.items():
            if year < since:
                continue
            listing = {
                "folderId": folder,
                "getNewListing": True,
                "start": 0,
                "end": 200,
                "sortColumn": "",
                "sortAscending": True,
            }
            rows = (await _post(client, archive, "FolderListingService.aspx/GetFolderListing2", listing))["results"]
            for row in rows:
                date = re.match(r"\d{4}-\d{2}-\d{2}", row["name"]) if row else None
                if date and archive.page_url(row["entryId"]) not in known:
                    meeting = await _meeting(client, archive, date[0], row["entryId"])
                    known[meeting.url] = meeting
                    print(f"{meeting.date}  {len(meeting.text):,} characters")
    return sorted(known.values(), key=lambda meeting: meeting.date, reverse=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("place", choices=sorted(ARCHIVES))
    parser.add_argument("--since", type=int, default=0, help="first year to download; default is everything")
    args = parser.parse_args()
    try:
        meetings = asyncio.run(download(args.place, args.since))
    except SourceProblem as problem:
        print(f"error: {problem}", file=sys.stderr)
        return 1
    print(f"{len(meetings)} meetings in {save_meetings(args.place, meetings)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
