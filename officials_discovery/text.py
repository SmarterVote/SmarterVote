"""Names, slugs, HTML and other small text helpers shared by the officials generators."""

from __future__ import annotations

import html
import re
import unicodedata
from datetime import datetime
from difflib import SequenceMatcher
from typing import Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlsplit

from officials_discovery.model import SourceProblem
from shared.party_labels import normalize_party

_LETTER_FOLDS = str.maketrans(
    {
        "ø": "o",
        "Ø": "O",
        "đ": "d",
        "Đ": "D",
        "ð": "d",
        "Ð": "D",
        "æ": "ae",
        "Æ": "AE",
        "œ": "oe",
        "Œ": "OE",
        "ł": "l",
        "Ł": "L",
        "ß": "ss",
        "þ": "th",
        "Þ": "TH",
        "ı": "i",
    }
)
SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}


def fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text.translate(_LETTER_FOLDS))
    return "".join(ch for ch in decomposed if not unicodedata.category(ch).startswith("M"))


def candidate_slug(name: str) -> str:
    """Python twin of candidateSlug in web/src/lib/utils/format.ts."""
    slug = re.sub(r"[^a-z0-9]+", "-", fold(name).lower()).strip("-")
    if not slug:
        raise SourceProblem(f"no slug for {name!r}")
    return slug


def words(name: str) -> List[str]:
    parts = re.split(r"[^a-z0-9]+", fold(name).lower())
    return [part for part in parts if part and part not in SUFFIXES]


def same_surname(left: str, right: str) -> bool:
    return bool(words(left)) and bool(words(right)) and words(left)[-1] == words(right)[-1]


def has_surname(name: str, surname: str) -> bool:
    """True when every word of the surname is in the name ("Hernández" in "Pablo Hernández Rivera")."""
    return bool(words(surname)) and set(words(surname)) <= set(words(name))


def text_of(fragment: str) -> str:
    """Visible text of an HTML fragment, without footnotes."""
    fragment = re.sub(r"<(script|style|sup)\b.*?</\1>", "", fragment, flags=re.S)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def lines_of(fragment: str) -> List[str]:
    """Visible text split where the page breaks the line."""
    broken = re.sub(r"<br\s*/?>|</(?:p|div|li|h\d|tr)>", "\x00", fragment)
    return [line for line in (text_of(part) for part in broken.split("\x00")) if line]


def table_rows(page: str) -> Iterable[List[str]]:
    """Every table row in a page, as raw HTML cells."""
    page = re.sub(r"\sdata-mw='[^']*'", "", page)
    for row in re.findall(r"<tr\b.*?</tr>", page, flags=re.S):
        yield re.findall(r"<t[hd]\b.*?</t[hd]>", row, flags=re.S)


def long_date(text: str) -> Optional[str]:
    match = re.match(r"([A-Z][a-z]+) (\d{1,2}), (\d{4})", text)
    if not match:
        return None
    return datetime.strptime(" ".join(match.groups()), "%B %d %Y").date().isoformat()


def dash_phone(phone: Optional[str]) -> Optional[str]:
    digits = re.sub(r"\D", "", phone or "")
    return f"{digits[:3]}-{digits[3:6]}-{digits[6:]}" if len(digits) == 10 else None


def clean_url(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    url = re.sub(r"^h+ttp", "http", url.strip())  # one dataset has an "hhttps://"
    return url if urlsplit(url).scheme in ("http", "https") and urlsplit(url).hostname else None


def party_label(raw: str) -> str:
    """The site's label. State affiliates of the Democratic Party are shown as
    Democratic, as Congress and the NGA list them, so one delegation is one party."""
    label = normalize_party(raw)
    squeezed = re.sub(r"[^a-z]", "", label.lower())
    if squeezed.startswith("democratic") or squeezed in ("dfl", "democrat"):
        return "Democratic"
    return "Republican" if squeezed == "republican" else label


def source(title: str, url: str) -> Dict[str, str]:
    return {"title": title, "url": url}


# --------------------------------------------------------------------------
# People's names
# --------------------------------------------------------------------------

_HONORIFIC = re.compile(r"^(?:the\s+)?(?:hon(?:orable)?|judge|dr|mr|mrs|ms|rev|reverend|sheriff|mayor)\b\.?\s+", re.I)
_VACANT = re.compile(r"\bvacan(?:t|cy)\b", re.I)
_CAPS_FIXES = (
    (re.compile(r"\b(Mc|O')([a-z])"), lambda m: m[1] + m[2].upper()),
    (re.compile(r"\b(Ii|Iii|Iv)\b"), lambda m: m[0].upper()),
)

#: Short forms used only to recognise one person in two sources, never to rename anyone.
_SHORT_FORMS = [
    set(group.split())
    for group in (
        "albert al bert|alexander alex|allen allan alan|andrew andy drew|anthony tony|barbara barb|benjamin ben|bernard bernie|"
        "charles charlie chuck chas|christopher chris|christine chris christy|clifford cliff|cynthia cindy|daniel dan danny|"
        "david dave|deborah debra debbie|dennis denny|donald don donnie|douglas doug|edward ed eddie|elizabeth liz beth betty|"
        "eugene gene|frances fran|francis frank|franklin frank|frederick fred fredrick|gerald jerry gerry|gregory greg|"
        "harold hal|henry hank|jacob jake|jacqueline jackie|james jim jimmy jimmie|jeffrey jeff jeffery|jennifer jenny jen|jerome jerry|"
        "john johnny jon jack|jonathan jon|joseph joe joey|joshua josh|judith judy|katherine kathy catherine cathy kate katie|"
        "kenneth ken kenny|kimberly kim|lawrence larry|leonard len|leslie les|louis lou louie|margaret maggie peggy|matthew matt|"
        "michael mike|mitchell mitch|nathan nate|nathaniel nate|nicholas nick|pamela pam|patricia pat patty tricia|patrick pat|"
        "peter pete|phillip phil philip|randall randy|raymond ray|rebecca becky|richard rick dick ricky rich|"
        "robert bob bobby rob robbie|ronald ron ronnie|russell russ|samuel sam sammy|sandra sandy|scott scotty|stephen steve steven|"
        "susan sue suzanne|terrence terry|theodore ted teddy|theresa teresa|thomas tom tommy|timothy tim|vernon vern|"
        "victoria vicki vickie vicky|vincent vince|walter walt|wesley wes|william bill billy will willie|zachary zach zack"
    ).split("|")
]


def is_vacant(name: str) -> bool:
    """True when the source itself says the seat is vacant; a blank is not that."""
    return bool(_VACANT.search(name))


def clean_name(raw: str) -> str:
    """A display name as the source gives it, without honorifics and without shouting."""
    name = re.sub(r"[“”]", '"', re.sub(r"[‘’`]", "'", raw))
    name = re.sub(r"\s+", " ", re.sub(r"\([^)]*\)", " ", name)).strip(" ,;")
    while _HONORIFIC.match(name) and len(name.split()) > 2:
        name = _HONORIFIC.sub("", name, count=1)
    if name.isupper() or name.islower():
        name = re.sub(r"[A-Za-z]+(?:'[a-z]\b)?", lambda m: m[0].capitalize(), name.lower())
        for pattern, fix in _CAPS_FIXES:
            name = pattern.sub(fix, name)
    # "MItchell": the shift key was held too long.
    name = re.sub(r"\b([A-Z])([A-Z])([a-z]{4,})\b", lambda m: m[1] + m[2].lower() + m[3], name)
    name = re.sub(r"(?<=[a-z\"]),?\s+(Jr|Sr)\b\.?$", r" \1.", name)
    name = re.sub(r",\s+(II|III|IV)$", r" \1", name)
    return re.sub(r"\.$", "", name) if re.search(r"[a-z]{3}\.$", name) else name


def split_name(name: str) -> Tuple[str, str]:
    """First name and surname. The surname is the last word that is not a suffix."""
    parts = [part for part in re.sub(r"\"[^\"]*\"", " ", name).replace(",", " ").split()]
    while len(parts) > 2 and parts[-1].rstrip(".").lower() in SUFFIXES:
        parts.pop()
    return parts[0], parts[-1]


def _suffix(name: str) -> str:
    last = re.split(r"[\s,]+", name.strip())[-1].rstrip(".").lower()
    return last if last in SUFFIXES else ""


def _same_given(left: str, right: str) -> bool:
    if left == right or (min(len(left), len(right)) == 1 and left[0] == right[0]):
        return True
    if min(len(left), len(right)) >= 6 and SequenceMatcher(None, left, right).ratio() >= 0.8:
        return True  # "Kristen" and "Kristin".
    return any(left in group and right in group for group in _SHORT_FORMS)


def same_person(left: str, right: str) -> bool:
    """Whether two sources mean one person, given that both name the same office and place.

    The surname must agree, allowing for a married name or a small misspelling, and so must a
    given name, initial or usual short form. "Jr." and "Sr." are two people.
    """
    a, b = words(left), words(right)
    if not a or not b:
        return False
    if _suffix(left) and _suffix(right) and _suffix(left) != _suffix(right):
        return False
    given = any(_same_given(x, y) for x in a[:-1] for y in b[:-1])
    if a[-1] == b[-1]:
        return given or len(a) == 1 or len(b) == 1
    first = _same_given(a[0], b[0])
    if first and min(len(a[-1]), len(b[-1])) >= 4 and SequenceMatcher(None, a[-1], b[-1]).ratio() >= 0.8:
        return True
    # "Rachelle Hipp Miller" and "Rachelle Hipp": a surname kept as a middle name.
    return first and len(a[0]) > 1 and len(b[0]) > 1 and (a[-1] in b[1:] or b[-1] in a[1:])
