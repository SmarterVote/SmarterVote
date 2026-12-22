"""How close a forecast rating says a race is."""

_CLOSENESS = {"tossup": 0, "tilt": 1, "lean": 2, "likely": 3, "safe": 4}
_RANKS = {f"{name}{side}": rank for name, rank in _CLOSENESS.items() for side in (("",) if name == "tossup" else ("_d", "_r"))}
_UNRATED = 5
_BANDS = {0: "competitive", 1: "competitive", 2: "competitive", 3: "likely", 4: "safe", _UNRATED: "unrated"}

COMPETITIVE_RATINGS = frozenset(rating for rating, rank in _RANKS.items() if _BANDS[rank] == "competitive")


def closeness_rank(rating: str | None) -> int:
    """0 for a tossup up to 4 for a safe seat, 5 when unrated."""
    return _RANKS.get(rating or "", _UNRATED)


def competitiveness_band(rating: str | None) -> str:
    return _BANDS[closeness_rank(rating)]
