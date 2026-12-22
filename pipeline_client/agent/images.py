"""Image URL validation, accessibility checking, and candidate image resolution."""

import asyncio
import csv
import hashlib
import io
import logging
import os
import re
import unicodedata
from html.parser import HTMLParser
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple
from urllib.parse import unquote, urljoin, urlparse

import httpx

from shared.model_catalog import DEFAULT_IMAGE_VISION_MODEL
from shared.us_states import FIFTY_STATES

from .ballotpedia import lookup_candidate_image as _ballotpedia_lookup
from .ballotpedia import state_name_in_text
from .errors import is_control_flow_exception
from .image_denylist import image_key, is_denied_image
from .image_vision import inspect_candidate_photo
from .run_budget import RunBudget
from .utils import make_logger
from .web_tools import _WIKIMEDIA_API_UA, MAX_PAGE_BYTES, _get_validated, _serper_image_search, ssrf_request_hook
from .wikimedia_hosts import is_wikimedia_file_host

logger = logging.getLogger("pipeline")
# Validate every request (redirect hops included) against the SSRF guard.
_SSRF_HOOKS = {"request": [ssrf_request_hook]}

_IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif")

_BROWSER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
_COMMONS_FILE_PAGE = "commons.wikimedia.org/wiki/File:"


def _image_host(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""


def _host_matches(host: str, domains: Sequence[str]) -> bool:
    return any(host == domain or host.endswith("." + domain) for domain in domains)


def _url_path(url: str) -> str:
    try:
        return unquote(urlparse(url).path)
    except ValueError:
        return ""


def _basename(url: str) -> str:
    return _url_path(url).rsplit("/", 1)[-1]


def _basename_stem(url: str) -> str:
    return re.sub(r"\.[A-Za-z0-9]{2,5}$", "", _basename(url)).strip()


_NON_PHOTO_TOKENS = frozenset(
    {
        "avatar",
        "badge",
        "background",
        "banner",
        "collage",
        "family",
        "favicon",
        "footerbg",
        "herobg",
        "homepage",
        "icon",
        "obit",
        "obituary",
        "landscape",
        "logo",
        "mountain",
        "placeholder",
        "seal",
        "socialshare",
        "social-share",
        "sprite",
        "submit-photo",
        "submitphoto",
        "torch",
        "wordmark",
    }
)


class _PageImageParser(HTMLParser):
    """Collect image metadata from a candidate's known web page."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.images: List[Tuple[str, str, int, int, str, int]] = []
        self._text_parts: List[str] = []
        self._text_len = 0
        self._open_tags: List[Tuple[str, bool]] = []

    @property
    def text(self) -> str:
        return "".join(self._text_parts)

    def handle_data(self, data: str) -> None:
        self._text_parts.append(data)
        self._text_len += len(data)

    def handle_endtag(self, tag: str) -> None:
        for position in range(len(self._open_tags) - 1, -1, -1):
            if self._open_tags[position][0] == tag:
                del self._open_tags[position:]
                return

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        values = {key: value or "" for key, value in attrs}
        if tag not in _VOID_HTML_TAGS:
            marker = f"{values.get('class', '')} {values.get('id', '')}".lower()
            self._open_tags.append((tag, any(token in marker for token in _ROTATING_WIDGET_TOKENS)))
        if tag == "meta":
            property_name = (values.get("property") or values.get("name") or "").lower()
            if property_name in {"og:image", "og:image:url", "og:image:secure_url", "twitter:image"}:
                self.images.append((values.get("content", ""), property_name, 0, 0, "", self._text_len))
            return
        # A slide in a rotating widget usually shows somebody else, even on the candidate's own page.
        if tag != "img" or any(is_widget for _, is_widget in self._open_tags):
            return

        source = values.get("data-image") or values.get("data-src") or values.get("src") or ""
        alt = values.get("alt") or values.get("title") or ""
        try:
            width = int(values.get("width", "0"))
            height = int(values.get("height", "0"))
        except ValueError:
            width = height = 0
        self.images.append((source, "img", width, height, alt, self._text_len))


def _fold_accents(value: str) -> str:
    """Strip diacritics: ASCII tokenization would otherwise lose a surname such as "Peña"."""
    return "".join(ch for ch in unicodedata.normalize("NFKD", value) if not unicodedata.combining(ch))


def _tokens(value: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", _fold_accents(value).lower()))


def _name_tokens(candidate_name: str) -> set[str]:
    return {token for token in _tokens(candidate_name) if len(token) >= 3}


_WIKIMEDIA_NON_CANDIDATE_QUALIFIERS = frozenset(
    {"actor", "actress", "band", "composer", "director", "footballer", "musician", "singer"}
)


def _is_untrusted_wikimedia_match(url: str, candidate_name: str) -> bool:
    """True if a Wikimedia file's name does not name this candidate, or names a performer's or athlete's page."""
    if not is_wikimedia_file_host(url) or not _name_tokens(candidate_name):
        return False
    return not _filename_names_candidate(url, candidate_name) or bool(
        _name_tokens(unquote(url)) & _WIKIMEDIA_NON_CANDIDATE_QUALIFIERS
    )


# Deliberately narrower than shared.name_variants, whose merged groups would let a photo of
# Samantha pass for Samuel. Prefix forms (dan/daniel) need no entry.
_GIVEN_NAME_NICKNAMES = frozenset(
    frozenset(pair)
    for pair in (
        ("bill", "william"),
        ("bob", "robert"),
        ("jim", "james"),
        ("mike", "michael"),
        ("tom", "thomas"),
        ("dick", "richard"),
        ("chuck", "charles"),
        ("liz", "elizabeth"),
        ("peggy", "margaret"),
        ("ted", "edward"),
        ("ted", "theodore"),
        ("joe", "joseph"),
        ("steve", "stephen"),
        ("steven", "stephen"),
        ("andy", "andrew"),
        ("tony", "anthony"),
        ("katie", "katherine"),
        ("katie", "kathryn"),
        ("kate", "katherine"),
        ("kate", "kathryn"),
    )
)


_IMAGE_SUFFIX = re.compile(r"\.(?:avif|bmp|gif|heic|jfif|jpe?g|png|svg|tiff?|webp)$", re.IGNORECASE)


def _split_words(basename: str) -> List[str]:
    """Lower-cased words of a filename, camelCase split, single letters kept."""
    return [word.lower() for word in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", _IMAGE_SUFFIX.sub("", basename))]


def _filename_words(url: str) -> List[str]:
    return _split_words(_fold_accents(_basename(url)))


def _filename_tokens(url: str) -> set[str]:
    """Filename words plus the unsplit runs, so "McCollum" is found as well as "mc" and "collum"."""
    return _tokens(_basename(url)) | set(_filename_words(url))


def _given_names_match(left: str, right: str) -> bool:
    """True for the same given name, a prefix form of it (dan/daniel), or a known nickname."""
    if left == right:
        return True
    if min(len(left), len(right)) >= 3 and (left.startswith(right) or right.startswith(left)):
        return True
    return frozenset((left, right)) in _GIVEN_NAME_NICKNAMES


def _filename_names_candidate(url: str, candidate_name: str) -> bool:
    """True if an image filename names this candidate rather than a namesake.

    The surname must appear, with a matching given name, and a lone initial before the
    surname must be the candidate's own: "Robert_E._Murray" is not Robert P. Murray.
    """
    surname = _candidate_surname(candidate_name)
    if not surname:
        return True
    file_tokens = _filename_tokens(url)
    if surname not in file_tokens:
        return False
    given = _name_tokens(candidate_name) - _NAME_SUFFIX_TOKENS - {surname}
    if given and not any(_given_names_match(g, token) for g in given for token in file_tokens - {surname}):
        return False
    mine = _middle_initial(candidate_name)
    words = _filename_words(url)
    return not mine or all(len(before) != 1 or before == mine for before, word in zip(words, words[1:]) if word == surname)


# Photo and CMS jargon: these words must not count toward "this file is named after a person".
_FILENAME_NON_NAME_TOKENS = frozenset(
    {
        "ballotpedia",
        "campaign",
        "candidate",
        "congress",
        "congressional",
        "copy",
        "crop",
        "cropped",
        "district",
        "final",
        "governor",
        "headshot",
        "house",
        "image",
        "img",
        "large",
        "new",
        "official",
        "photo",
        "picture",
        "portrait",
        "profile",
        "representative",
        "senate",
        "senator",
        "small",
        "square",
        "thumb",
        "thumbnail",
        "updated",
        "web",
        "rep",
        "sen",
        "gov",
        "avatar",
        "banner",
        "default",
        "edit",
        "file",
        "gallery",
        "hero",
        "media",
        "old",
        "photos",
        "pic",
        "pics",
        "post",
        "press",
        "resized",
        "scaled",
        "screenshot",
        "shot",
        "upload",
    }
)


def _filename_person_tokens(url: str) -> List[str]:
    """Return the words of an image filename that could be part of a person's name.

    Accents are not folded: the given-name leniency in _is_mismatched_person_filename would widen.
    """
    return [
        word
        for word in _split_words(_basename(url))
        # The vowel test drops hex runs inside a GUID filename.
        if len(word) >= 3 and word not in _FILENAME_NON_NAME_TOKENS and re.search(r"[aeiouy]", word)
    ]


_NAME_SUFFIX_TOKENS = frozenset({"esq", "jnr", "jr", "snr", "sr", "ii", "iii", "iv", "v", "vi"})


def _candidate_surname(candidate_name: str) -> Optional[str]:
    """Return the candidate's surname, ignoring a generational suffix."""
    tokens = [t.lower() for t in re.findall(r"[A-Za-z]+", _fold_accents(candidate_name))]
    tokens = [t for t in tokens if len(t) >= 2 and t not in _NAME_SUFFIX_TOKENS]
    return tokens[-1] if tokens else None


def _middle_initial(name: str) -> Optional[str]:
    """Return a lone middle initial from "Robert P. Murray", else None."""
    parts = re.findall(r"[A-Za-z]+", _fold_accents(name))
    if len(parts) < 3:
        return None
    middles = [p for p in parts[1:-1] if len(p) == 1]
    return middles[0].lower() if len(middles) == 1 else None


def _names_a_different_middle_initial(url: str, candidate_name: str) -> bool:
    """True if the file is "First X. Last" for this candidate's first and last names but another initial."""
    mine = _middle_initial(candidate_name)
    if not mine:
        return False
    first = re.findall(r"[a-z]+", _fold_accents(candidate_name).lower())[0]
    surname = _candidate_surname(candidate_name)
    words = _filename_words(url)
    return any(
        (before, after) == (first, surname) and len(initial) == 1 and initial != mine
        for before, initial, after in zip(words, words[1:], words[2:])
    )


def _is_mismatched_person_filename(url: str, candidate_name: str) -> bool:
    """True if an image filename is named after a different person.

    The page is not proof: Ballotpedia served ``Audrey_Hatch_20240808_095600.jpg`` under
    ``alt="Image of Dan Osborn"``.
    """
    if _names_a_different_middle_initial(url, candidate_name):
        return True
    # Only Ballotpedia names files after people by convention; a campaign host's filename
    # is as likely a slogan ("GrahamforMaine_HeroPhoto.jpg").
    if "ballotpedia" not in url.lower():
        return False
    surname = _candidate_surname(candidate_name)
    file_tokens = _filename_person_tokens(url)
    # One bare token is too weak a signal to overrule the page it came from.
    if not surname or len(file_tokens) < 2:
        return False
    # Joined, because the camelCase split breaks "McGuire" apart.
    if surname in "".join(_split_words(_basename(url))):
        return False
    # Self-uploads often carry only a given name ("meet-paige.jpg"). Whole tokens, so "Dan" is not found in "Jordan".
    if _name_tokens(candidate_name).intersection(file_tokens):
        return False
    # Ballotpedia misspells names ("Tom_Periello"); proximity means little for a short surname.
    return len(surname) < 5 or not any(_within_edit_distance(surname, token, 2) for token in file_tokens)


def _within_edit_distance(left: str, right: str, limit: int) -> bool:
    """True if `left` and `right` are at most `limit` single-character edits apart."""
    if abs(len(left) - len(right)) > limit:
        return False
    previous = list(range(len(right) + 1))
    for i, lch in enumerate(left, 1):
        current = [i]
        for j, rch in enumerate(right, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (lch != rch)))
        previous = current
    return previous[-1] <= limit


# Site-wide social-share cards, never a portrait even when they pass the extension check.
_GENERIC_CARD_MARKERS = (
    "/static/img/social",
    "/social/",
    "fec-data",
    "og-default",
    "default-og",
    "opengraph",
    "twitter-card",
    "sharecard",
    "share-card",
    "fb_share",
    "fb-share",
    # jackson.house.gov/images/facebook-meta.jpg is the House seal.
    "facebook-meta",
    "og-image",
    "og_image",
    "twitter-image",
    "twitter_image",
    "social-web",
)

# Obituary and memorial sites picture namesakes, not current candidates.
_MEMORIAL_IMAGE_MARKERS = (
    "/obituaries/",
    "/obituary/",
    "/deceased/",
    "/in-memoriam/",
    "findagrave",
    "funeralhome",
    "funeral-home",
    "legacy.com",
    "tributearchive",
    "dignitymemorial",
)

# Policy one-pagers, yard signs and buttons sit beside real photos in a site's media directory.
_CAMPAIGN_COLLATERAL_TOKENS = (
    "agenda",
    "brochure",
    "bumper",
    "button",
    "sticker",
    "flyer",
    "infographic",
    "priorities",
    "to-do",
    "todo",
    "yard-sign",
    "yardsign",
    "_plan_",
    "-plan-",
    "plan_for",
    "plan-for",
)

# A theme directory alone proves nothing: WordPress campaign sites serve real headshots from
# wp-content/themes/, so the filename must also read as furniture (_SITE_FURNITURE_TOKENS).
_SITE_THEME_DIR_MARKERS = (
    "/templates/",
    "/template/",
    "/themes/",
    "/theme/",
)

# Matched anywhere in the host name, to cover regional and CDN variants.
_NON_PORTRAIT_HOSTS = (
    # Licensed stock libraries: namesakes and models, and not ours to republish.
    "gettyimages.com",
    "gettyimages.co",
    "shutterstock.com",
    "alamy.com",
    "istockphoto.com",
    "dreamstime.com",
    "depositphotos.com",
    "stock.adobe.com",
    "123rf.com",
    "bigstockphoto.com",
    # Crowdfunding banners.
    "gofundme.com",
    "gofund.me",
    "kickstarter.com",
    "indiegogo.com",
    "givebutter.com",
    # Retail products, matched by surnames that are common nouns (a pendant light for Raelyn Light).
    "thdstatic.com",
    "lowes.com",
    "walmartimages.com",
    "media-amazon.com",
    "ssl-images-amazon.com",
    "ebayimg.com",
    "wayfair.com",
    "etsystatic.com",
    "shopifycdn.com",
    "cdn.shopify.com",
    "scene7.com",
    # U.S. Term Limits pledge cards: captioned graphics, some showing another person or a map.
    "termlimits.com",
)


def _is_non_portrait_host(url: str) -> bool:
    host = _image_host(url)
    return any(marker in host for marker in _NON_PORTRAIT_HOSTS) or "/productimages/" in _url_path(url).lower()


# Kept narrow: a "sidebar" or "related" block holds the infobox portrait on Ballotpedia and Wikipedia.
_ROTATING_WIDGET_TOKENS = (
    "carousel",
    "slideshow",
    "slick-",
    "swiper",
    "lightbox",
)

_VOID_HTML_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)

_SITE_FURNITURE_TOKENS = (
    "header",
    "masthead",
    "footer",
    "nav",
    "hero",
    "slider",
    "slideshow",
    "carousel",
    "divider",
    "watermark",
)


# A CMS auto-name ("download-83.png", "unnamed.jpg") is article art, not a portrait tied to a person.
_GENERIC_CMS_FILENAME_RE = re.compile(r"^(?:download|unnamed|untitled|image|img|photo|picture|file|default)[-_ ]?\d*$")


def _looks_like_generic_cms_filename(url: str) -> bool:
    return bool(_GENERIC_CMS_FILENAME_RE.match(_basename(url).rsplit(".", 1)[0].strip().lower()))


def _looks_like_site_furniture(haystack: str) -> bool:
    """True for template art (a stock banner), not a portrait stored in a theme."""
    return any(marker in haystack for marker in _SITE_THEME_DIR_MARKERS) and any(
        token in haystack for token in _SITE_FURNITURE_TOKENS
    )


def _contains_word(haystack: str, token: str) -> bool:
    """True if `token` appears in lower-case `haystack` and a word (or its plural "s") ends there.

    So "icon" is not found in "nikiconforti". Only the end is checked, since names run on
    before the token ("halliewebsiteshoffnerhomepage.png").
    """
    return re.search(rf"{re.escape(token)}s?(?![a-z])", haystack) is not None


def _looks_like_non_photo(url: str, alt: str = "") -> bool:
    haystack = unquote(f"{url} {alt}").lower()
    # Some CMSes join words with "+" ("Social+Share+Card").
    unified = re.sub(r"[+_\s]+", "-", haystack)
    return (
        any(_contains_word(haystack, token) or _contains_word(unified, token) for token in _NON_PHOTO_TOKENS)
        or any(
            marker in haystack for marker in (*_GENERIC_CARD_MARKERS, *_MEMORIAL_IMAGE_MARKERS, *_CAMPAIGN_COLLATERAL_TOKENS)
        )
        or _looks_like_site_furniture(haystack)
        or any(
            check(url)
            for check in (
                _looks_like_generic_cms_filename,
                _is_non_portrait_host,
                _looks_like_archival_photo,
                _is_video_thumbnail,
                _looks_like_ui_icon_asset,
                _is_seo_spam_host,
                _looks_like_social_card,
                _looks_like_banner_crop,
                _is_wikimedia_occupational_namesake,
                _looks_like_endorsement_badge,
            )
        )
    )


# Material Design sizes ("linkedin_white_28dp.png") and shared social-glyph directories.
_UI_ICON_PATTERNS = (
    re.compile(r"_\d{2,3}dp(?:[-_.]|$)"),
    re.compile(r"/(?:sociallinks|social-icons?|icons?)/"),
)


def _looks_like_ui_icon_asset(url: str) -> bool:
    path = _url_path(url).lower()
    return any(pattern.search(path) for pattern in _UI_ICON_PATTERNS)


# Gambling-spam farms recycle image hosts; none of these words appears in a campaign photo's URL.
_SEO_SPAM_PATTERN = re.compile(r"(?:^|[^a-z])(?:situs|judi|bandar|pkv|sbobet|slot[-_]?gacor)(?:[^a-z]|$)")


def _is_seo_spam_host(url: str) -> bool:
    return bool(_SEO_SPAM_PATTERN.search(unquote(url).lower()))


_SOCIAL_CARD_PATTERN = re.compile(
    r"(?:^|[-_.])(?:og[-_]?image|opengraph|social[-_](?:card|share|image)|twitter[-_]card)(?:[-_.]|$)"
)
_SOCIAL_CARD_PATH_PATTERN = re.compile(r"/(?:og|opengraph|social[-_]?card|social[-_]?share)/")


def _looks_like_social_card(url: str) -> bool:
    """True for an Open Graph preview card, branding even on the candidate's own domain.

    Card generators name the file after the candidate, so the path is checked too
    ("linktr.ee/og/image/wingfieldforcongress.jpg").
    """
    return bool(
        _SOCIAL_CARD_PATH_PATTERN.search(_url_path(url).lower()) or _SOCIAL_CARD_PATTERN.search(_basename(url).lower())
    )


_BANNER_DIMENSIONS_PATTERN = re.compile(r"(?:^|[-_])(\d{2,5})x(\d{2,5})(?:[-_.]|$)")


def _looks_like_banner_crop(url: str) -> bool:
    """True when the filename's own dimensions are at least twice as wide as tall ("Update2-1920x860.jpg")."""
    match = _BANNER_DIMENSIONS_PATTERN.search(_basename(url).lower())
    if not match:
        return False
    width, height = int(match.group(1)), int(match.group(2))
    return bool(height) and width / height >= 2.0


# Qualifiers that describe the file or a politician, so are no evidence of a namesake.
_WIKIMEDIA_SAFE_QUALIFIERS = frozenset(
    {
        "attorney",
        "congress",
        "congressional",
        "congressman",
        "congresswoman",
        "crop",
        "cropped",
        "governor",
        "headshot",
        "house",
        "judge",
        "mayor",
        "official",
        "photo",
        "politician",
        "portrait",
        "representative",
        "resized",
        "retouched",
        "scaled",
        "senate",
        "senator",
        "uncropped",
    }
)

# Distinctive words only: "new" or "west" in a qualifier says nothing about a state.
_US_STATE_WORDS = frozenset(name.split()[-1].lower() for name in FIFTY_STATES.values())

_PARTY_STATE_TAG = re.compile(r"^[rdi]-[a-z]{2}$")


def _is_wikimedia_occupational_namesake(url: str) -> bool:
    """True for a Wikimedia file disambiguated to somebody else, e.g. "Ryan_Kelly_(American_football).JPG".

    A shared name defeats every other name check, so MediaWiki's qualifier is the only signal.
    """
    # commons.wikimedia.org serves the File: pages.
    if not (is_wikimedia_file_host(url) or _image_host(url) == "commons.wikimedia.org"):
        return False
    return any(_is_namesake_qualifier(qualifier) for qualifier in _wikimedia_qualifiers(_basename(url).lower()))


def _wikimedia_qualifiers(basename: str) -> Iterator[str]:
    """Yield each parenthetical or hyphenated ("Peter_Williams_-_JPS_Norton") qualifier in a filename."""
    yield from re.findall(r"\(([^)]*)\)", basename)
    stem = re.sub(r"\.[a-z0-9]{2,4}$", "", basename)
    # Without the parentheticals, so " - " inside one is not read as a suffix.
    hyphenated = re.search(r"[_ ]-[_ ](.+)$", re.sub(r"\([^)]*\)", " ", stem))
    if hyphenated:
        yield hyphenated.group(1)


# What was done to the file; these can trail a real qualifier ("- JPS Norton cropped").
_FILE_PROCESSING_WORDS = frozenset(
    {
        "alt",
        "background",
        "bw",
        "clean",
        "color",
        "colour",
        "copy",
        "crop",
        "cropped",
        "cutout",
        "dark",
        "edit",
        "edited",
        "final",
        "flipped",
        "grayscale",
        "greyscale",
        "large",
        "light",
        "loose",
        "new",
        "old",
        "resized",
        "retouched",
        "rotated",
        "scaled",
        "small",
        "square",
        "thumb",
        "tight",
        "transparent",
        "uncropped",
        "wide",
    }
)


def _is_namesake_qualifier(qualifier: str) -> bool:
    """True when a qualifier describes somebody other than a candidate.

    Official portraits carry digits ("119th Congress"), a party tag ("R-TN") or a political word.
    """
    inner = qualifier.strip()
    if any(character.isdigit() for character in inner) or _PARTY_STATE_TAG.match(inner):
        return False
    words = set(re.findall(r"[a-z]+", inner)) - _FILE_PROCESSING_WORDS
    return bool(words) and not words & (_WIKIMEDIA_SAFE_QUALIFIERS | _US_STATE_WORDS)


# Party endorsement seals sit on the candidate's own site beside real portraits.
_ENDORSEMENT_BADGE_PATTERNS = (
    re.compile(r"(?:^|[-_])[a-z]{2}(?:gop|dems?|dp|rp)[-_](?:endorsed|candidate)(?:[-_.]|$)"),
    re.compile(r"(?:^|[-_])(?:endorsed|endorsement)(?:[-_.]|$)"),
)


def _looks_like_endorsement_badge(url: str) -> bool:
    basename = _basename(url).lower()
    return any(pattern.search(basename) for pattern in _ENDORSEMENT_BADGE_PATTERNS)


# A video frame matches on its title alone ("CATCHING UP WITH TIM & TEAGAN!") and shows anybody.
_VIDEO_THUMBNAIL_HOSTS = re.compile(
    r"^(?:i\d*\.ytimg\.com|img\.youtube\.com|vumbnail\.com|(?:i\.)?[a-z0-9-]*\.?vimeocdn\.com)$"
)


def _is_video_thumbnail(url: str) -> bool:
    return bool(_VIDEO_THUMBNAIL_HOSTS.match(_image_host(url)))


def _looks_like_archival_photo(url: str) -> bool:
    """True if the filename carries a pre-1980 year, which means a historical namesake."""
    # "-1920w" and "1920x1000" are responsive-image dimensions, not years.
    years = re.findall(r"(?<![\dxX])(1[89]\d{2})(?![\dwhxWHX])", _basename(url))
    return any(int(year) <= 1979 for year in years)


def _looks_like_social_profile_avatar(url: str) -> bool:
    return _image_host(url) == "pbs.twimg.com" and "/profile_images/" in _url_path(url).lower()


def _looks_like_govtrack_reference_headshot(url: str) -> bool:
    return _image_host(url) == "www.govtrack.us" and "/static/legislator-photos/" in _url_path(url).lower()


# Characters of page text between an image and the candidate's name. One questionnaire entry
# fits in "near"; "far" still favours the right half of a two-candidate page.
_NAME_PROXIMITY_NEAR = 1200
_NAME_PROXIMITY_FAR = 4000


def _name_text_offsets(text: str, candidate_name: str) -> List[int]:
    """Return offsets where the candidate's full name appears in page text."""
    tokens = [token for token in re.findall(r"[A-Za-z0-9]+", candidate_name) if len(token) >= 3]
    if len(tokens) < 2:
        return []
    pattern = r"\b" + r"\W+(?:\w+\W+){0,2}?".join(tokens) + r"\b"
    return [match.start() for match in re.finditer(pattern, text, re.IGNORECASE)]


def _extract_page_image_urls(html: str, page_url: str, candidate_name: str) -> List[str]:
    """Return candidate page images ordered from most to least likely portrait."""
    parser = _PageImageParser()
    parser.feed(html)
    name_tokens = _name_tokens(candidate_name)
    name_offsets = _name_text_offsets(parser.text, candidate_name)
    ranked: List[Tuple[int, int, int, str]] = []
    seen: set[str] = set()

    for index, (raw_url, source, width, height, alt, text_offset) in enumerate(parser.images):
        if not raw_url:
            continue
        url = urljoin(page_url, raw_url)
        if url.startswith("http://"):
            url = f"https://{url[7:]}"
        if url in seen or not _is_valid_image_url(url) or _looks_like_non_photo(url, alt):
            continue
        if _is_mismatched_person_filename(url, candidate_name):
            continue
        seen.add(url)

        searchable = unquote(f"{url} {alt}").lower()
        score = (
            50 if source == "og:image" else 45 if source.startswith("og:image") else 35 if source == "twitter:image" else 20
        )
        score += 25 * len(name_tokens & _tokens(searchable))
        if "photo" in searchable or "headshot" in searchable or "portrait" in searchable:
            score += 15
        if width >= 600 and height >= 600:
            score += 20
        elif width >= 300 and height >= 300:
            score += 10
        if source == "img" and width and height and width / height > 3:
            score -= 20
        # A voter guide's og:image is one hero shared by every candidate, so the image printed
        # nearest this candidate's name has to outrank it.
        distance = min((abs(offset - text_offset) for offset in name_offsets), default=0)
        if name_offsets and distance <= _NAME_PROXIMITY_NEAR:
            score += 60
        elif name_offsets and distance <= _NAME_PROXIMITY_FAR:
            score += 25
        ranked.append((score, -distance, -index, url))

    return [url for _, _, _, url in sorted(ranked, reverse=True)]


# Newsroom pages that profile the field one by one, often the only published photo of a minor candidate.
_CANDIDATE_PROFILE_MARKERS = (
    "meet-the-candidates",
    "meet the candidates",
    "questionnaire",
    "voter-guide",
    "voter guide",
    "candidate-profile",
    "who-is-running",
)

# Reference and finance sites whose page image is a generic card (Ballotpedia has its own lookup).
_NON_HEADSHOT_HOSTS = (
    # Financial-adviser profiles: it served "wayne-verity" for Wayne Thornton.
    "ameriprisecontent.com",
    "fec.gov",
    "opensecrets.org",
    "followthemoney.org",
    "ballotpedia.org",
    "votesmart.org",
    "congress.gov",
    "govtrack.us",
)


def _is_crawlable_page(url: Any) -> bool:
    return (
        isinstance(url, str)
        and url.startswith(("http://", "https://"))
        and not any(host in _image_host(url) for host in _NON_HEADSHOT_HOSTS)
    )


def _candidate_page_urls(candidate: Dict[str, Any]) -> List[str]:
    """Return known candidate pages, preferring candidate-specific profile URLs."""
    name_tokens = _name_tokens(str(candidate.get("name", "")))
    pages: List[Tuple[int, str]] = []
    website = candidate.get("website")
    if isinstance(website, str) and website.startswith(("http://", "https://")):
        pages.append((20, website))

    for link in candidate.get("links", []):
        if not isinstance(link, dict) or not _is_crawlable_page(link.get("url")):
            continue
        path = _url_path(link["url"]).lower()
        score = 10
        if link.get("type") == "official" and path.strip("/"):
            score += 20
        if "/candidate/" in path or name_tokens & _tokens(path):
            score += 30
        pages.append((score, link["url"]))

    for source in candidate.get("summary_sources", []):
        if not isinstance(source, dict) or not _is_crawlable_page(source.get("url")):
            continue
        haystack = f"{_url_path(source['url'])} {source.get('title') or ''}".lower()
        if any(marker in haystack for marker in _CANDIDATE_PROFILE_MARKERS):
            pages.append((25, source["url"]))

    deduped: Dict[str, str] = {}
    for _, url in sorted(pages, key=lambda item: item[0], reverse=True):
        deduped.setdefault(url.rstrip("/"), url)
    return list(deduped.values())[:8]


async def _lookup_known_page_image(candidate: Dict[str, Any]) -> Optional[str]:
    """Extract a direct image URL from known candidate website/profile pages."""
    headers = {"User-Agent": _BROWSER_UA}
    try:
        async with httpx.AsyncClient(timeout=12, follow_redirects=False, event_hooks=_SSRF_HOOKS) as client:
            for page_url in _candidate_page_urls(candidate):
                try:
                    # Truncated at the cap, not rejected: the image tags live near the top.
                    response = await _get_validated(client, page_url, headers=headers, max_bytes=MAX_PAGE_BYTES)
                    response.raise_for_status()
                except Exception:
                    continue
                if "html" not in response.headers.get("content-type", "").lower():
                    continue
                for image_url in _extract_page_image_urls(response.text, str(response.url), candidate.get("name", "")):
                    found = await _accessible_image_url(image_url)
                    if found and not _looks_like_govtrack_reference_headshot(found):
                        return found
    except Exception as exc:
        logger.debug("Candidate page image lookup failed: %s", exc)
    return None


# Facebook's crawler proxy: answers ".../profile_pic.jpg" with an HTML page, and its URLs expire.
_EPHEMERAL_IMAGE_HOSTS = ("fbsbx.com",)

# Voter guides, fundraising platforms and party committees: the photo is usually genuine, but its
# host tells the reader whose side the page is on, so it is used only when nothing neutral exists.
_PARTISAN_IMAGE_HOSTS = (
    "ivoterguide.com",
    "bluevoterguide.org",
    "justicedemocrats.com",
    "actblue.com",
    "winred.com",
    "anedot.com",
    "gop.com",
    "democrats.org",
    "dccc.org",
    "dscc.org",
    "nrcc.org",
    "nrsc.org",
    "dga.net",
    "rga.org",
    "lp.org",
    "gp.org",
    # State parties whose domain carries no party word.
    "ncdp.org",
    "dfl.org",
    "nddemnpl.org",
    "rpof.org",
    "rpv.org",
)
# Matched at the end of the domain label ("texasgop", "nhdems"), which keeps "demographics" and "goprotect" out.
_PARTY_COMMITTEE_LABEL = re.compile(r"(?:gop|dems|democrats|democraticparty|republicans|republicanparty)$")
# Newspapers share the singular endings (pressdemocrat.com), so these count only after a state name or code.
_STATE_PARTY_SINGULAR_LABEL = re.compile(r"^([a-z]+?)(?:dem|democrat|republican)$")
_PARTY_COMMITTEE_TLDS = frozenset({"org", "com", "net", "us"})


def _is_party_committee_host(host: str) -> bool:
    labels = [label for label in host.split(".") if label]
    # The .gop TLD is reserved for Republican party organisations.
    if labels and labels[-1] == "gop":
        return True
    if len(labels) < 2 or labels[-1] not in _PARTY_COMMITTEE_TLDS:
        return False
    if _PARTY_COMMITTEE_LABEL.search(labels[-2]):
        return True
    singular = _STATE_PARTY_SINGULAR_LABEL.match(labels[-2])
    return bool(singular) and singular.group(1) in {*FIFTY_STATES, *_SQUASHED_STATES.values()}


_COUNTRY_SECOND_LEVEL_LABELS = frozenset({"ac", "co", "com", "edu", "gov", "net", "org"})


def _registrable_host(url: str) -> str:
    """Approximate registrable domain: the last two labels, or three under a "co.uk"-style suffix."""
    labels = [label for label in _image_host(url).split(".") if label]
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in _COUNTRY_SECOND_LEVEL_LABELS:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def is_partisan_image_host(url: Any) -> bool:
    if not isinstance(url, str):
        return False
    host = _image_host(url)
    return _host_matches(host, _PARTISAN_IMAGE_HOSTS) or _is_party_committee_host(host)


def is_ephemeral_image_host(url: Any) -> bool:
    return isinstance(url, str) and _host_matches(_image_host(url), _EPHEMERAL_IMAGE_HOSTS)


def _is_valid_image_url(url: Any) -> bool:
    """True only if the URL looks like a direct image file, not a web page.

    commons.wikimedia.org/wiki/File: URLs are pages; only the Wikimedia file hosts serve files.
    """
    if not isinstance(url, str) or not url.startswith(("http://", "https://")) or is_ephemeral_image_host(url):
        return False
    try:
        path = urlparse(url).path.lower().rstrip("/")
    except ValueError:
        return False
    # Vector art is a logo or icon. Checked before the hosts: Wikimedia serves party logos as SVG.
    if path.endswith(".svg"):
        return False
    host = _image_host(url)
    return (
        path.endswith(_IMAGE_EXTENSIONS)
        or is_wikimedia_file_host(url)
        or (_host_matches(host, ("ballotpedia.org",)) and "/wiki/images/" in path)
        or _host_matches(host, ("cloudfront.net", "githubusercontent.com", "twimg.com", "fbcdn.net", "brightspotcdn.com"))
    )


_IMAGE_MAGIC = (
    b"\xff\xd8\xff",  # JPEG
    b"\x89PNG\r\n\x1a\n",  # PNG
    b"GIF87a",
    b"GIF89a",
    b"BM",  # BMP
    b"II*\x00",  # TIFF, little-endian
    b"MM\x00*",  # TIFF, big-endian
)


def sniff_image_bytes(head: bytes) -> Optional[bool]:
    """Whether the first bytes of a body are an image. None when there are no bytes to judge."""
    if not head:
        return None
    if any(head.startswith(magic) for magic in _IMAGE_MAGIC):
        return True
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return True
    # ISO-BMFF images: AVIF and HEIC carry "ftyp" at offset 4.
    if head[4:8] == b"ftyp" and head[8:12] in {b"avif", b"avis", b"heic", b"heix", b"mif1", b"msf1"}:
        return True
    return False


def _content_type_verdict(response: Any) -> Optional[bool]:
    """True for image/*, False for anything that is positively not an image, None when undecided.

    Octet-stream and a missing header are undecided: real image CDNs (CivicEngine) serve
    headshots that way, so the bytes have to decide.
    """
    content_type = (response.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if not content_type or content_type in {"binary/octet-stream", "application/octet-stream", "application/binary"}:
        return None
    return content_type.startswith("image/") and content_type != "image/svg+xml"


def _body_verdict(response: Any) -> Optional[bool]:
    """Judge a byte-range response by its first bytes; None when it carried none."""
    head = bytes(getattr(response, "content", b"")[:64])
    return False if head.lstrip()[:1] == b"<" else sniff_image_bytes(head)


async def _sniff_url_is_image(client: Any, url: str, headers: Dict[str, str]) -> Optional[bool]:
    """Fetch the first bytes of *url* and sniff them. None when the probe itself fails."""
    try:
        response = await client.get(url, headers=headers)
        if response.status_code >= 400:
            return None
        return False if _content_type_verdict(response) is False else _body_verdict(response)
    except Exception:
        return None


_WIKIMEDIA_HASH_PATH_RE = re.compile(r"/([0-9a-f])/(\1[0-9a-f])/([^/]+)")


def _is_rate_limited_wikimedia_file(url: str) -> bool:
    """True if a URL Wikimedia rate-limited (429) is still safe to keep unverified.

    When the path carries Commons' md5 folders (``/a/ab/File.jpg``) they must match the
    filename, so a fabricated path is not kept on the strength of a 429.
    """
    path = urlparse(url).path
    if _image_host(url) != "upload.wikimedia.org" or not path.lower().endswith(_IMAGE_EXTENSIONS):
        return False
    match = _WIKIMEDIA_HASH_PATH_RE.search(path)
    if not match:
        return True
    filename = unquote(match.group(3)).replace(" ", "_")
    return hashlib.md5(filename.encode("utf-8")).hexdigest().startswith(match.group(2))


async def _check_url_accessible(url: str) -> Tuple[bool, str]:
    """Check that a URL loads *and is an image*, returning (accessible, final_url after redirects).

    Status alone is not enough: ``lookaside.fbsbx.com`` answers 200 with an HTML shim. A probe
    that cannot tell keeps the URL, because a false reject leaves a candidate with no photo.
    """
    # Wikimedia blocks browser user agents sent by automated clients.
    on_wikimedia = _host_matches(_image_host(url), ("wikimedia.org", "wikipedia.org"))
    headers = {"User-Agent": _WIKIMEDIA_API_UA if on_wikimedia else _BROWSER_UA}
    range_headers = {**headers, "Range": "bytes=0-63"}
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=True, event_hooks=_SSRF_HOOKS) as client:
            response = await client.head(url, headers=headers)
            head_refused = response.status_code in (405, 501)
            if head_refused:
                response = await client.get(url, headers=range_headers)
            final_url = str(response.url)
            if response.status_code == 429 and _is_rate_limited_wikimedia_file(final_url):
                logger.debug("Wikimedia rate-limited %s (429); keeping it unverified", url)
                return True, final_url
            if response.status_code not in (200, 206):
                return False, url
            verdict = _content_type_verdict(response)
            if verdict is None:
                verdict = (
                    _body_verdict(response) if head_refused else await _sniff_url_is_image(client, final_url, range_headers)
                )
            if verdict is False:
                logger.debug("Rejecting %s: served %s, not an image", url, response.headers.get("content-type"))
                return False, url
            return True, final_url
    except Exception:
        return False, url


def _wikimedia_original_image_url(url: str) -> Optional[str]:
    """Return the original Wikimedia upload URL for a thumbnail URL."""
    if _image_host(url) != "upload.wikimedia.org":
        return None
    parsed = urlparse(url)
    # /wikipedia/<project>/thumb/<a>/<ab>/<File>/<width>px-<File>
    parts = parsed.path.split("/")
    if "thumb" not in parts:
        return None
    index = parts.index("thumb")
    if index < 2 or len(parts) <= index + 3 or not parts[-2]:
        return None
    return parsed._replace(path="/".join(parts[:index] + parts[index + 1 : -1]), query="", fragment="").geturl()


# A standard Wikimedia thumbnail step that covers the site's largest avatar at 2x; originals run to 8 MB.
WIKIMEDIA_THUMB_WIDTH = 250
_WIKIMEDIA_THUMBABLE = (".jpg", ".jpeg", ".png", ".gif")


def wikimedia_thumbnail_url(url: Any, width: int = WIKIMEDIA_THUMB_WIDTH) -> Optional[str]:
    """The ``/thumb/.../{width}px-File`` form of an upload.wikimedia.org original or thumbnail, or None."""
    if not isinstance(url, str) or _image_host(url) != "upload.wikimedia.org":
        return None
    parsed = urlparse(_wikimedia_original_image_url(url) or url)
    # /wikipedia/<project>/<a>/<ab>/<File>
    parts = parsed.path.split("/")
    if len(parts) < 6 or "thumb" in parts or not parts[-1].lower().endswith(_WIKIMEDIA_THUMBABLE):
        return None
    thumb_path = "/".join(parts[:3] + ["thumb"] + parts[3:] + [f"{width}px-{parts[-1]}"])
    return parsed._replace(path=thumb_path, query="", fragment="").geturl()


async def _accessible_image_url(url: str) -> Optional[str]:
    """Return *url*, or the image file it redirects to, if it loads as an image."""
    if not _is_valid_image_url(url):
        return None
    accessible, final_url = await _check_url_accessible(url)
    if not accessible:
        return None
    return final_url if _is_valid_image_url(final_url) else url


async def _prefer_wikimedia_thumbnail(candidate: Dict[str, Any], log: Callable[[str, str], None]) -> None:
    """Store a verified thumbnail in place of a full-size Wikimedia original.

    Wikimedia refuses to "thumbnail" a file narrower than the requested width; the original then stays.
    """
    thumb = wikimedia_thumbnail_url(candidate.get("image_url"))
    if not thumb or thumb == candidate["image_url"]:
        return
    found = await _accessible_image_url(thumb)
    if found:
        candidate["image_url"] = found
        log("info", f"  [{candidate.get('name', '')}] Stored Wikimedia {WIKIMEDIA_THUMB_WIDTH}px thumbnail")


async def _best_accessible_image_url(url: str) -> Optional[str]:
    """Return the best form of *url* that loads as an image, or None.

    A Wikimedia file is tried as a sized thumbnail first: Wikimedia asks hotlinkers to use
    those, and serves them where it throttles originals.
    """
    for form in dict.fromkeys((wikimedia_thumbnail_url(url), _wikimedia_original_image_url(url), url)):
        found = await _accessible_image_url(form) if form else None
        if found:
            return found
    return None


async def _lookup_wikipedia_image(candidate_name: str, context: str = "") -> Optional[str]:
    """Return the lead image of the Wikipedia page whose title carries the candidate's full name, or None.

    The bare name is searched first, then the name with *context* ("Senator Arkansas").
    """
    # opensearch is fuzzy ("Sam Mead" -> "Sam Mendes"), and a surname alone is not enough
    # ("Dave Matthews Band" for David Matthews).
    candidate_tokens = _name_tokens(candidate_name)

    async def _query(client: httpx.AsyncClient, **params: str) -> Any:
        response = await client.get(
            "https://en.wikipedia.org/w/api.php",
            params={**params, "format": "json"},
            headers={"User-Agent": _WIKIMEDIA_API_UA},
        )
        response.raise_for_status()
        return response.json()

    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=True, event_hooks=_SSRF_HOOKS) as client:
            for query in [candidate_name, f"{candidate_name} {context}"] if context else [candidate_name]:
                found = await _query(client, action="opensearch", search=query, limit="3")
                for title in found[1] if len(found) > 1 else []:
                    if not candidate_tokens <= _name_tokens(title):
                        logger.debug("Rejected Wikipedia match %r for %r: full name not present", title, candidate_name)
                        continue
                    data = await _query(
                        client, action="query", titles=title, prop="pageimages", pithumbsize="1000", redirects="1"
                    )
                    for page in data.get("query", {}).get("pages", {}).values():
                        thumb = page.get("thumbnail", {}).get("source", "")
                        # A redirect can land on another page, so the resolved title is judged again.
                        title_tokens = _name_tokens(str(page.get("title") or title))
                        if candidate_tokens and (
                            not candidate_tokens <= title_tokens or title_tokens & _WIKIMEDIA_NON_CANDIDATE_QUALIFIERS
                        ):
                            continue
                        if is_wikimedia_file_host(thumb) and not _is_untrusted_wikimedia_match(thumb, candidate_name):
                            return thumb
    except Exception as e:
        logger.debug("Candidate image lookup failed: %s", e)
    return None


async def _lookup_ballotpedia_image(candidate_name: str, state: Optional[str] = None) -> Optional[str]:
    """Return a Ballotpedia thumbnail URL, or None. *state* tells the candidate from a namesake."""
    image_url = await _ballotpedia_lookup(candidate_name, state=state)
    return None if image_url and _looks_like_non_photo(image_url) else image_url


async def _resolve_wikimedia_commons(url: str) -> Optional[str]:
    """Convert a commons.wikimedia.org/wiki/File: page URL to its direct upload URL, or None."""
    if _COMMONS_FILE_PAGE not in url:
        return None
    filename = url.split("/wiki/File:", 1)[1]
    accessible, final_url = await _check_url_accessible(f"https://commons.wikimedia.org/wiki/Special:FilePath/{filename}")
    return final_url if accessible and is_wikimedia_file_host(final_url) else None


async def _lookup_serper_image(
    candidate_name: str, context: Optional[str] = None, run_budget: RunBudget | None = None
) -> Optional[str]:
    """Return the best-matching accessible photo from Searlo image search, or None."""
    name_tokens = _name_tokens(candidate_name)
    surname = _candidate_surname(candidate_name)
    queries = [f"{candidate_name} candidate portrait", candidate_name]
    if context:
        queries.insert(0, f"{candidate_name} {context} headshot")

    scored: Dict[str, int] = {}
    try:
        for query in queries:
            for result in await _serper_image_search(query, num_results=10, run_budget=run_budget):
                img_url = result.get("imageUrl")
                if not _is_valid_image_url(img_url) or img_url in scored:
                    continue
                title, page_url = str(result.get("title") or ""), unquote(str(result.get("url") or ""))
                if (
                    _looks_like_non_photo(img_url, title)
                    or any(marker in page_url.lower() for marker in _MEMORIAL_IMAGE_MARKERS)
                    or _is_rejected_candidate_image(img_url, candidate_name)
                ):
                    continue
                described = _tokens(title)
                # A page address is full of places ("/bell-county-fair"), so it counts only with the full name.
                if name_tokens and name_tokens <= _tokens(page_url):
                    described |= _tokens(page_url)
                if surname and surname not in described | _tokens(unquote(img_url)):
                    continue
                # A partisan host ranks below any neutral hit.
                scored[img_url] = 10 * len(name_tokens & described) - (100 if is_partisan_image_host(img_url) else 0)
            if any(score >= 10 for score in scored.values()):
                break

        for img_url in sorted(scored, key=scored.__getitem__, reverse=True):
            found = await _accessible_image_url(img_url)
            if found:
                return found
    except Exception as e:
        logger.debug("Image search fast path failed: %s", e)
    return None


# As state outlets spell them ("newjerseyglobe.com"); two-letter codes collide with ordinary words.
# DC is absent: its own papers are named "Washington...".
_SQUASHED_STATES = {code: name.replace(" ", "").lower() for code, name in FIFTY_STATES.items()}


_NATIONAL_OUTLETS_NAMED_FOR_A_PLACE = frozenset(
    {
        "kansascity",
        "newyorker",
        "newyorkpost",
        "newyorktimes",
        "nypost",
        "nytimes",
        "washingtonexaminer",
        "washingtonian",
        "washingtonmonthly",
        "washingtonpost",
        "washingtontimes",
    }
)


def _host_names_another_state(url: str, race_id: Optional[str], candidate_name: str = "") -> bool:
    """True if the image host is another state's outlet, which pictures that state's politicians.

    A host containing the candidate's surname is their own site ("virginiafoxx.com" in North Carolina).
    """
    own = _SQUASHED_STATES.get((race_id or "").split("-", 1)[0].lower())
    if not own:
        return False
    # Only the registrable domain: a CDN names its region in a subdomain ("bloximages.newyork1.vip.townnews.com").
    label = re.sub(r"[^a-z]", "", _registrable_host(url).split(".", 1)[0])
    surname = _candidate_surname(candidate_name) or ""
    if label in _NATIONAL_OUTLETS_NAMED_FOR_A_PLACE or (len(surname) >= 3 and surname in label):
        return False
    return any(label.startswith(state) and state != own for state in _SQUASHED_STATES.values())


def _rejection_reason(url: str, candidate_name: str, race_id: Optional[str] = None) -> Optional[str]:
    """Why *url* must never be shown for this candidate, or None. *race_id* adds the host's state check."""
    if is_denied_image(url):
        return "was rejected by a human audit"
    if _looks_like_non_photo(url):
        return "is not a portrait of a candidate"
    if _is_mismatched_person_filename(url, candidate_name) or _is_untrusted_wikimedia_match(url, candidate_name):
        return "is filed under another person's name"
    if _host_names_another_state(url, race_id, candidate_name):
        return "is hosted by another state's outlet"
    return None


def _is_rejected_candidate_image(url: str, candidate_name: str) -> bool:
    return _rejection_reason(url, candidate_name) is not None


def _last_resort_reason(url: str) -> Optional[str]:
    """Why *url*, though the right person, is used only when nothing better exists, or None."""
    if _looks_like_govtrack_reference_headshot(url):
        return "is a low-resolution reference photo"
    if _looks_like_social_profile_avatar(url):
        return "is a social profile avatar"
    if is_partisan_image_host(url):
        return "is hosted by a partisan guide or party site"
    return None


def _is_congress_portrait(url: str) -> bool:
    """True for a Bioguide portrait (``bioguide.congress.gov`` or the unitedstates.github.io mirror)."""
    host = _image_host(url)
    if host == "unitedstates.github.io":
        return _url_path(url).lower().startswith("/images/congress/")
    return _host_matches(host, ("bioguide.congress.gov",))


# Every member of Congress by Bioguide ID; the historical file covers former members running again.
_LEGISLATOR_ROSTER_URLS = (
    "https://unitedstates.github.io/congress-legislators/legislators-current.csv",
    "https://unitedstates.github.io/congress-legislators/legislators-historical.csv",
)
_BIOGUIDE_ID_RE = re.compile(r"^[A-Z]\d{6}$")
_bioguide_members: Optional[Dict[str, Dict[str, str]]] = None


async def _fetch_bioguide_members() -> Dict[str, Dict[str, str]]:
    """Fetch {bioguide_id: name fields} for every current and former member; {} on failure."""
    members: Dict[str, Dict[str, str]] = {}
    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True, event_hooks=_SSRF_HOOKS) as client:
            for roster_url in _LEGISLATOR_ROSTER_URLS:
                response = await client.get(roster_url, headers={"User-Agent": _WIKIMEDIA_API_UA})
                response.raise_for_status()
                for row in csv.DictReader(io.StringIO(response.text)):
                    bioguide_id = str(row.get("bioguide_id") or "").strip().upper()
                    if bioguide_id and bioguide_id not in members:
                        members[bioguide_id] = {
                            key: str(row.get(key) or "").strip()
                            for key in ("first_name", "middle_name", "last_name", "nickname")
                        }
    except Exception as exc:
        logger.info("Bioguide member roster unavailable (%s); congressional portraits stay incumbent-only", exc)
        return {}
    return members


async def _bioguide_member_names() -> Dict[str, Dict[str, str]]:
    """Return the Bioguide member roster, fetched once per process. A failed fetch is not cached."""
    global _bioguide_members
    if not _bioguide_members:
        _bioguide_members = await _fetch_bioguide_members()
    return _bioguide_members


def _bioguide_id(url: str) -> Optional[str]:
    """The Bioguide ID a congressional portrait URL is keyed by, else None."""
    stem = _basename_stem(url).upper()
    return stem if _is_congress_portrait(url) and _BIOGUIDE_ID_RE.match(stem) else None


def _candidate_is_bioguide_member(candidate_name: str, member: Dict[str, str]) -> bool:
    """True if *candidate_name* names this Bioguide member (surname, given name/nickname, middle initial)."""
    surname = _candidate_surname(candidate_name)
    if not surname or surname != _candidate_surname(member.get("last_name", "")):
        return False
    parts = re.findall(r"[a-z]+", _fold_accents(candidate_name).lower())
    parts = [part for part in parts if part not in _NAME_SUFFIX_TOKENS]
    member_given = re.findall(
        r"[a-z]{2,}",
        _fold_accents(" ".join(member.get(key, "") for key in ("first_name", "nickname", "middle_name"))).lower(),
    )
    if len(parts) < 2 or not any(_given_names_match(parts[0], other) for other in member_given):
        return False
    mine = _middle_initial(candidate_name)
    member_middle = _fold_accents(member.get("middle_name", "")).strip().lower()
    return not mine or not member_middle or member_middle[0] == mine


def _is_wrong_candidate_for_race(
    url: str,
    candidate: Dict[str, Any],
    other_images: Sequence[str],
    other_names: Sequence[str],
    bioguide_members: Optional[Dict[str, Dict[str, str]]] = None,
) -> Optional[str]:
    """Return why a newly found photo belongs to someone else in the race, else None.

    ny-house-05-2026 gave a challenger the incumbent's Bioguide portrait from a page covering
    both, so a non-incumbent gets one only when *bioguide_members* names them as that member.
    """
    identity = _image_identity(url)
    if any(other == url or (identity and _image_identity(other) == identity) for other in other_images if other):
        return "is another candidate's current image"
    if _is_congress_portrait(url) and not candidate.get("incumbent"):
        member = (bioguide_members or {}).get(_bioguide_id(url) or "")
        if not member or not _candidate_is_bioguide_member(str(candidate.get("name") or ""), member):
            return "is a congressional portrait, but this candidate is not an incumbent"
        if any(other and _candidate_is_bioguide_member(other, member) for other in other_names):
            return "is a congressional portrait that also names another candidate in this race"
    # "Senator_Dan_Sullivan.jpg" cannot tell Daniel S. Sullivan from Dan J. Sullivan.
    if is_wikimedia_file_host(url) and any(
        _candidate_surname(other) and _filename_names_candidate(url, other) for other in other_names
    ):
        return "names another candidate in this race as well"
    return None


async def _resolve_single_image(
    candidate: Dict[str, Any],
    *,
    agent_loop_fn: Callable,
    model: str,
    on_log: Optional[Callable] = None,
    race_id: Optional[str] = None,
    max_iterations: int = 10,
    office: str = "",
    jurisdiction: str = "",
    run_budget: RunBudget | None = None,
    other_images: Sequence[str] = (),
    other_names: Sequence[str] = (),
) -> None:
    """Validate and resolve image_url for a single candidate in-place.

    *other_images* and *other_names* are the race's other candidates' current
    photos and names; a newly found photo matching one of them is refused.
    """
    log = make_logger(on_log)
    name = candidate.get("name", "unknown")

    async def _refused(url: str, source: str) -> bool:
        """Apply every identity guard to a newly found photo, logging a refusal."""
        reason = _rejection_reason(url, name)
        if not reason:
            needs_roster = _is_congress_portrait(url) and not candidate.get("incumbent")
            members = await _bioguide_member_names() if needs_roster else None
            reason = _is_wrong_candidate_for_race(url, candidate, other_images, other_names, members)
        if reason:
            log("info", f"  [{name}] {source} image {reason} - skipping it")
        return reason is not None

    current_url = candidate.get("image_url") or None
    last_resort: Optional[str] = None
    problem: Optional[str] = "is missing"
    if current_url:
        problem = _rejection_reason(current_url, name, race_id)
        if not problem and _COMMONS_FILE_PAGE in current_url:
            current_url = await _resolve_wikimedia_commons(current_url)
            problem = _rejection_reason(current_url, name, race_id) if current_url else "is an unresolvable Commons page"
    if current_url and not problem:
        problem = _last_resort_reason(current_url)
        if problem:
            last_resort = current_url
        else:
            best_url = await _best_accessible_image_url(current_url)
            if best_url:
                candidate["image_url"] = best_url
                log("info", f"  [{name}] Keeping existing image: {best_url[:80]}")
                return
            problem = "is dead or not a direct image file"
    candidate["image_url"] = None
    log("info", f"  [{name}] Existing image {problem} - searching")

    context = " ".join(part for part in (jurisdiction, office) if part)
    # (source, lookup, whether the lookup already checked that the photo loads). Ballotpedia comes
    # before Wikipedia, whose famous namesakes outrank a down-ballot candidate.
    lookups: Tuple[Tuple[str, Callable, bool], ...] = (
        ("Ballotpedia", lambda: _lookup_ballotpedia_image(name, state=state_name_in_text(jurisdiction)), False),
        ("Wikipedia", lambda: _lookup_wikipedia_image(name, context=context), False),
        ("Candidate page", lambda: _lookup_known_page_image(candidate), True),
        ("Image search", lambda: _lookup_serper_image(name, context=context, run_budget=run_budget), True),
    )
    for source, lookup, loads in lookups:
        url = await lookup()
        if url and await _refused(url, source):
            continue
        if url and not loads:
            url = await _best_accessible_image_url(url)
        if not url:
            log("info", f"  [{name}] {source} found no usable image")
        elif is_partisan_image_host(url):
            last_resort = last_resort or url
            log("info", f"  [{name}] {source} image is partisan-hosted - keeping it only as a last resort")
        else:
            candidate["image_url"] = url
            log("info", f"  [{name}] {source} image confirmed: {url[:80]}")
            return

    if last_resort:
        candidate["image_url"] = last_resort
        log("info", f"  [{name}] Nothing better found - using last resort {last_resort[:80]}")
        return

    from .prompts import IMAGE_SEARCH_SYSTEM, IMAGE_SEARCH_USER

    log("info", f"  [{name}] Running agent image search...")
    try:
        result = await agent_loop_fn(
            IMAGE_SEARCH_SYSTEM,
            IMAGE_SEARCH_USER.format(candidate_name=name),
            model=model,
            on_log=on_log,
            race_id=race_id,
            max_iterations=max_iterations,
            phase_name=f"image-{name[:20]}",
            max_tokens=2048,
            run_budget=run_budget,
        )
        url = result.get("image_url")
        if url and _COMMONS_FILE_PAGE in url:
            url = await _resolve_wikimedia_commons(url)
        if url and await _refused(url, "Agent"):
            return
        url = await _best_accessible_image_url(url) if url else None
        candidate["image_url"] = url
        log("info", f"  [{name}] Agent image confirmed: {url[:80]}" if url else f"  [{name}] Agent found no usable image")
    except Exception as exc:
        if is_control_flow_exception(exc):
            raise
        log("warning", f"  [{name}] Image resolution error: {exc}")


async def _discard_if_not_a_headshot(
    candidate: Dict[str, Any],
    *,
    model: str = DEFAULT_IMAGE_VISION_MODEL,
    on_log: Optional[Callable] = None,
) -> None:
    """Look at the chosen photo and clear it if it is not a usable headshot.

    No key, an outage or an unreadable reply is no opinion, and leaves the photo alone.
    """
    url = candidate.get("image_url")
    api_key = os.getenv("OPENROUTER_API_KEY", "")
    if not url or not api_key:
        return

    log = make_logger(on_log)
    name = candidate.get("name", "unknown")
    verdict = await inspect_candidate_photo(url, model=model or DEFAULT_IMAGE_VISION_MODEL, api_key=api_key)
    if verdict is None:
        log("info", f"  [{name}] Image was not inspected (no usable verdict from the vision check) - keeping it")
    elif not verdict.usable:
        log("info", f"  [{name}] Image rejected on inspection ({verdict.reason}) - clearing")
        candidate["image_url"] = None
    elif verdict.has_branding:
        log("info", f"  [{name}] Image kept, but it carries overlaid text")


def _image_identity(url: str) -> str:
    """Key under which two candidates' photos count as the same picture.

    Thumbnailers vary the directory but keep the filename. A filename naming a person is that
    person's photo on any host; "headshot.jpg" is a different photo on every site.
    """
    stem = _basename_stem(url).lower()
    if not stem:
        return ""
    if _is_congress_portrait(url):
        return f"bioguide:{stem}"
    if len(_filename_person_tokens(url)) >= 2:
        return stem
    return f"{_registrable_host(url)}/{stem}"


def _drop_shared_candidate_images(candidates: List[Dict[str, Any]], log: Callable[[str, str], None]) -> int:
    """Clear a photo that several candidates in the race are using, except from the one its filename names.

    A vision check cannot catch this: it is a genuine headshot of a genuine candidate in the race.
    """
    by_identity: Dict[str, List[Dict[str, Any]]] = {}
    for candidate in candidates:
        url = candidate.get("image_url")
        identity = _image_identity(url) if isinstance(url, str) else ""
        if identity:
            by_identity.setdefault(identity, []).append(candidate)

    cleared = 0
    for identity, sharers in by_identity.items():
        if len(sharers) < 2:
            continue
        named = {t for t in _filename_tokens(sharers[0]["image_url"]) if len(t) >= 3} - _FILENAME_NON_NAME_TOKENS
        owners = [c for c in sharers if _candidate_surname(str(c.get("name", ""))) in named]
        for candidate in sharers:
            if owners == [candidate]:
                continue
            log(
                "info",
                f"  [{candidate.get('name', '')}] Image is also used by another candidate in this race "
                f"({identity}) - clearing",
            )
            candidate["image_url"] = None
            cleared += 1
    return cleared


def _restore_previous_image_if_cleared(
    candidate: Dict[str, Any],
    previous_url: Optional[str],
    *,
    replaced_by: Optional[str],
    race_id: Optional[str],
    log: Callable[[str, str], None],
    allow_last_resort: bool = False,
) -> None:
    """Put back a stored photo that a search discarded and failed to replace.

    A failed probe is weak evidence (Cloud Run has reported live Wikimedia portraits dead), but a
    photo that inspection itself rejected (*replaced_by* is the same file) stays cleared. A
    last-resort photo returns only if the search never finished, or its replacement was rejected.
    """
    if candidate.get("image_url") or not previous_url:
        return
    if replaced_by and image_key(replaced_by) == image_key(previous_url):
        return
    name = str(candidate.get("name") or "")
    if _rejection_reason(previous_url, name, race_id) or (_last_resort_reason(previous_url) and not allow_last_resort):
        return
    candidate["image_url"] = previous_url
    log("info", f"  [{name or 'unknown'}] No replacement found - keeping the previous image {previous_url[:80]}")


async def resolve_candidate_images(
    race_json: Dict[str, Any],
    *,
    agent_loop_fn: Callable,
    model: str,
    image_vision_model: str = DEFAULT_IMAGE_VISION_MODEL,
    on_log: Optional[Callable] = None,
    race_id: Optional[str] = None,
    max_iterations: int = 10,
    on_progress: Optional[Callable[[int, str], None]] = None,
    run_budget: RunBudget | None = None,
) -> None:
    """Validate and resolve image URLs for all candidates, running in parallel.

    *on_progress* receives the cumulative percentage and the name of the candidate just finished.
    """
    log = make_logger(on_log)
    candidates = [c for c in race_json.get("candidates", []) if isinstance(c, dict)]
    done = 0
    # Snapshot before the parallel searches start rewriting them.
    starting_images = [c.get("image_url") or "" for c in candidates]

    def _timeout(seconds: float, operation: str) -> Optional[float]:
        return run_budget.bounded_timeout(seconds, minimum_seconds=5.0, operation=operation) if run_budget else None

    async def _resolve(c: Dict[str, Any], previous_url: Optional[str], others: List[int]) -> None:
        resolved_url: Optional[str] = None
        allow_last_resort = True
        try:
            timeout = _timeout(60.0, "candidate image resolution")
            try:
                await asyncio.wait_for(
                    _resolve_single_image(
                        c,
                        agent_loop_fn=agent_loop_fn,
                        model=model,
                        on_log=on_log,
                        race_id=race_id,
                        max_iterations=max_iterations,
                        office=race_json.get("office", ""),
                        jurisdiction=race_json.get("jurisdiction", ""),
                        run_budget=run_budget,
                        other_images=[starting_images[i] for i in others if starting_images[i]],
                        other_names=[str(candidates[i].get("name") or "") for i in others],
                    ),
                    timeout,
                )
                allow_last_resort = False
            except asyncio.TimeoutError:
                log("warning", f"  [{c.get('name', 'unknown')}] Image search timed out")
            await _prefer_wikimedia_thumbnail(c, log)
            resolved_url = c.get("image_url") or None
            if is_denied_image(resolved_url):
                log("info", f"  [{c.get('name', 'unknown')}] Resolved image was rejected by a human audit - clearing")
                c["image_url"] = None
            elif resolved_url:
                timeout = _timeout(125.0, "candidate image inspection")
                try:
                    await asyncio.wait_for(_discard_if_not_a_headshot(c, model=image_vision_model, on_log=on_log), timeout)
                except asyncio.TimeoutError:
                    logger.info("Candidate image inspection timed out; keeping the resolved image")
                allow_last_resort = allow_last_resort or not c.get("image_url")
        finally:
            _restore_previous_image_if_cleared(
                c,
                previous_url,
                replaced_by=resolved_url,
                race_id=race_id,
                log=log,
                allow_last_resort=allow_last_resort,
            )

    async def _resolve_with_progress(index: int, c: Dict[str, Any]) -> None:
        nonlocal done
        await _resolve(c, c.get("image_url") or None, [i for i in range(len(candidates)) if i != index])
        done += 1
        if on_progress:
            try:
                on_progress(int(done / len(candidates) * 100), c.get("name", ""))
            except Exception as e:
                if is_control_flow_exception(e):
                    raise
                logger.debug("Image progress callback failed: %s", e)

    tasks = [asyncio.ensure_future(_resolve_with_progress(i, c)) for i, c in enumerate(candidates)]
    try:
        await asyncio.gather(*tasks)
    finally:
        # After a failure, no sibling may keep editing the race behind the caller's back.
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # Only visible once every candidate has been resolved.
    _drop_shared_candidate_images(candidates, log)
