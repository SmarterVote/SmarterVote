"""The tool that stores the race forecast."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable, Dict

from .common import Handler


def make_forecast_handlers(race_json: Dict[str, Any], log: Callable) -> Dict[str, Handler]:
    def set_forecast(args: Dict[str, Any]) -> str:
        rating = args["rating"]
        if rating not in {
            "safe_d",
            "likely_d",
            "lean_d",
            "tilt_d",
            "tossup",
            "tilt_r",
            "lean_r",
            "likely_r",
            "safe_r",
            "other",
        }:
            return f"ERROR: Forecast rating '{rating}' is not valid."
        confidence = args["confidence"]
        if confidence not in {"high", "medium", "low", "unknown"}:
            return f"ERROR: Forecast confidence '{confidence}' is not valid."

        predicted_winner_name = str(args.get("predicted_winner_name") or "").strip()
        if predicted_winner_name:
            active_names = {
                str(candidate.get("name") or "").strip().casefold()
                for candidate in race_json.get("candidates", [])
                if isinstance(candidate, dict) and not candidate.get("withdrawn")
            }
            if predicted_winner_name.casefold() not in active_names:
                return f"ERROR: Forecast winner '{predicted_winner_name}' is not in the active candidate roster."

        def _optional_probability(value: Any, field_name: str) -> float | None:
            if value in (None, ""):
                return None
            if not isinstance(value, (int, float)) or not 0 <= float(value) <= 1:
                raise ValueError(f"{field_name} must be a number from 0 to 1")
            return float(value)

        try:
            win_probability = _optional_probability(args.get("win_probability"), "win_probability")
            party_probabilities = {}
            for party, probability in (args.get("party_probabilities") or {}).items():
                normalized = _optional_probability(probability, f"party_probabilities[{party}]")
                if normalized is not None:
                    party_probabilities[str(party)] = normalized
        except ValueError as exc:
            return f"ERROR: {exc}"

        if win_probability is None:

            def _party_key(value: Any) -> str:
                key = str(value or "").strip().casefold()
                if key.endswith(" party"):
                    key = key[: -len(" party")].strip()
                return {"democrat": "democratic", "gop": "republican"}.get(key, key)

            predicted_party = _party_key(args.get("predicted_winner_party"))
            matching_probability = next(
                (
                    probability
                    for party, probability in party_probabilities.items()
                    if predicted_party and predicted_party == _party_key(party)
                ),
                None,
            )
            if matching_probability is not None:
                win_probability = matching_probability

        predicted_winner_party = args.get("predicted_winner_party")
        if isinstance(predicted_winner_party, str):
            predicted_winner_party = predicted_winner_party.strip()
        if not predicted_winner_party:
            if rating == "tossup":
                predicted_winner_party = "Toss-up"
            elif party_probabilities:
                max_party = max(party_probabilities.keys(), key=lambda k: party_probabilities[k])
                max_prob = party_probabilities[max_party]
                ties = [k for k, v in party_probabilities.items() if v == max_prob]
                if len(ties) == 1:
                    predicted_winner_party = max_party
                else:
                    incumbent = next(
                        (c for c in race_json.get("candidates", []) if isinstance(c, dict) and c.get("incumbent")), None
                    )
                    if incumbent and incumbent.get("party"):
                        inc_party = str(incumbent["party"]).lower()
                        if "democrat" in inc_party or inc_party == "d":
                            predicted_winner_party = "Democratic"
                        elif "republican" in inc_party or inc_party == "r":
                            predicted_winner_party = "Republican"

        forecast = {
            "predicted_winner_name": predicted_winner_name or None,
            "predicted_winner_party": predicted_winner_party or None,
            "win_probability": win_probability,
            "party_probabilities": party_probabilities,
            "margin_estimate": args.get("margin_estimate"),
            "rating": rating,
            "confidence": confidence,
            "rationale": str(args.get("rationale") or "").strip(),
            "takeaway": str(args.get("takeaway") or "").strip() or None,
            "key_reasons": [str(reason).strip() for reason in args.get("key_reasons") or [] if str(reason).strip()],
            "uncertainty": str(args.get("uncertainty") or "").strip() or None,
            "based_on_poll_count": max(0, int(args.get("based_on_poll_count") or 0)),
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "model": str(args.get("model") or ""),
            "source_urls": [str(url) for url in args.get("source_urls") or [] if str(url).strip()],
            "evidence_lineage": [
                {
                    "claim": str(item.get("claim") or "").strip(),
                    "source_url": str(item.get("source_url") or "").strip(),
                    "kind": str(item.get("kind") or "other"),
                    "inferred": bool(item.get("inferred", False)),
                }
                for item in args.get("evidence_lineage") or []
                if isinstance(item, dict)
                and str(item.get("claim") or "").strip()
                and str(item.get("source_url") or "").strip()
            ],
        }
        race_json["forecast"] = forecast
        log("info", f"    race.forecast updated ({rating})")
        return "Updated race.forecast."

    return {
        "set_forecast": set_forecast,
    }
