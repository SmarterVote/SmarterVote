"""An invented corner of Arkansas, and a fake web and model for officials research."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Callable, Dict, List

from shared.live_prices import LivePrices
from shared.model_catalog import MODEL_CATALOG
from shared.official_directory import OfficialsDirectory

if TYPE_CHECKING:
    from openai.types.chat import ChatCompletion


def _place(
    place_id: str, name: str, kind: str, counties: List[str] | None = None, website: str | None = None
) -> Dict[str, Any]:
    return {
        "id": place_id,
        "slug": place_id.split("/")[-1],
        "name": name,
        "kind": kind,
        "ocd_id": None,
        "county_ids": counties or [],
        "population": None,
        "website": website,
    }


def _official(
    slug: str, name: str, level: str, branch: str, office: str, title: str, place: str, **extra: Any
) -> Dict[str, Any]:
    first, last = name.split()[0], name.split()[-1]
    empty = (
        "seat party nonpartisan in_office_since term_start term_end term_end_basis elected image_url website contact_url email "
        "phone address"
    )
    return {
        **{key: None for key in empty.split()},
        "slug": slug,
        "name": name,
        "first_name": first,
        "last_name": last,
        "aliases": [],
        "level": level,
        "branch": branch,
        "office": office,
        "title": title,
        "jurisdiction_id": place,
        "confidence": "confirmed",
        "links": [],
        "sources": [{"title": f"{title} page", "url": f"https://example.org/{slug}"}],
        **extra,
    }


def arkansas_file() -> Dict[str, Any]:
    elm = ["ar/elm-county"]
    places = [
        _place("ar", "Arkansas", "state"),
        _place("ar/elm-county", "Elm County", "county"),
        _place("ar/birch-county", "Birch County", "county"),
        _place("ar/elmville", "Elmville", "municipality", elm, "https://elmville.example.gov"),
        _place("ar/oakton", "Oakton", "municipality", elm),
        _place("ar/elmville-schools", "Elmville School District", "school_district", elm),
        _place("ar/oakton-schools", "Oakton School District", "school_district", elm),
        _place("ar/house-10", "House District 10", "legislative_district", elm),
        _place("ar/house-11", "House District 11", "legislative_district", elm + ["ar/birch-county"]),
        _place("ar/house-12", "House District 12", "legislative_district", ["ar/birch-county"]),
        _place("ar/senate-5", "Senate District 5", "legislative_district", elm),
        _place("ar/circuit-4", "4th Judicial Circuit", "judicial_district", elm),
    ]
    officials = [
        _official("gale-attorney", "Gale Attorney", "state", "executive", "attorney_general", "Attorney General", "ar"),
        _official("sam-supreme", "Sam Supreme", "state", "judicial", "supreme_court", "Associate Justice", "ar"),
        _official("terry-star", "Terry Star", "county", "executive", "sheriff", "Sheriff", "ar/elm-county", in_office_since="2023-01-01"),
        _official("jo-peace", "Jo Peace", "county", "legislative", "county_legislator", "Justice of the Peace", "ar/elm-county", seat="District 1"),
        _official("bo-birch", "Bo Birch", "county", "executive", "sheriff", "Sheriff", "ar/birch-county"),
        _official("mel-mayor", "Mel Mayor", "municipal", "executive", "mayor", "Mayor", "ar/elmville"),
        _official("ode-oak", "Ode Oak", "municipal", "executive", "mayor", "Mayor", "ar/oakton"),
        _official("kim-board", "Kim Board", "school", "legislative", "school_board", "School Board Member", "ar/elmville-schools", seat="Zone 2"),
        _official("lee-board", "Lee Oakboard", "school", "legislative", "school_board", "School Board Member", "ar/oakton-schools"),
        _official("ann-ten", "Ann Ten", "state", "legislative", "state_house", "State Representative", "ar/house-10"),
        _official("ben-eleven", "Ben Eleven", "state", "legislative", "state_house", "State Representative", "ar/house-11"),
        _official("cy-twelve", "Cy Twelve", "state", "legislative", "state_house", "State Representative", "ar/house-12"),
        _official("sue-five", "Sue Five", "state", "legislative", "state_senate", "State Senator", "ar/senate-5"),
        _official("pat-bench", "Pat Bench", "state", "judicial", "trial_court", "Circuit Judge", "ar/circuit-4"),
    ]  # fmt: skip
    counts: Dict[tuple, int] = {}
    for official in officials:
        key = (official["jurisdiction_id"], official["office"])
        counts[key] = counts.get(key, 0) + 1
    coverage = [
        {
            "jurisdiction_id": place,
            "office": office,
            "expected": n,
            "found": n,
            "vacant": 0,
            "status": "complete",
            "note": None,
        }
        for (place, office), n in counts.items()
    ]
    return {
        "schema_version": "state_officials.v1",
        "state": "AR",
        "as_of": "2026-12-01",
        "jurisdictions": places,
        "officials": officials,
        "coverage": coverage,
    }


def real_directory(states: List[Dict[str, Any]] | None = None) -> OfficialsDirectory:
    """The repository's federal officials with the invented state file."""
    from shared.official_directory import default_data_dir

    federal = json.loads((default_data_dir() / "officials.json").read_text(encoding="utf-8"))
    return OfficialsDirectory.from_files(federal, [arkansas_file()] if states is None else states)


def catalog_prices(**changes: Dict[str, Any]) -> LivePrices:
    """A live list that agrees with the catalog, except for *changes* by model id."""
    listed = {
        model: {"prompt": str(spec.input_per_m / 1e6), "completion": str(spec.output_per_m / 1e6)}
        for model, spec in MODEL_CATALOG.items()
    }
    return LivePrices({**listed, **changes})


def reply(content: str = "", tool: tuple[str, Dict[str, Any]] | None = None, cost: float | None = 0.001) -> ChatCompletion:
    """One chat completion, as the OpenAI SDK returns it from OpenRouter."""
    # Imported here because the races API tests share this file and do not install the SDK.
    from openai.types.chat import ChatCompletion

    message: Dict[str, Any] = {"role": "assistant", "content": content or None}
    if tool:
        call = {"name": tool[0], "arguments": json.dumps(tool[1])}
        message["tool_calls"] = [{"id": "call-1", "type": "function", "function": call}]
    return ChatCompletion.model_validate(
        {
            "id": "r",
            "object": "chat.completion",
            "created": 0,
            "model": "m",
            "choices": [{"index": 0, "finish_reason": "tool_calls" if tool else "stop", "message": message}],
            "usage": {"prompt_tokens": 1_000, "completion_tokens": 100, "total_tokens": 1_100, "cost": cost},
        }
    )


class FakeModel:
    """Stands in for the OpenRouter client. ``answer(request)`` returns a reply or raises."""

    def __init__(self, answer: Callable[[Dict[str, Any]], Any]) -> None:
        self.answer = answer
        self.requests: List[Dict[str, Any]] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **request: Any) -> Any:
        self.requests.append(request)
        result = self.answer(request)
        if isinstance(result, BaseException):
            raise result
        return result
