"""Turns run options into a role-to-model map. The models themselves live only in :mod:`shared.model_catalog`."""

from __future__ import annotations

from typing import Any, Dict, Mapping, Optional

from shared.model_catalog import (
    ADJUDICATOR_MODEL,
    DEFAULT_CHAMBER_FORECAST_MODEL,
    DEFAULT_RESEARCH_MODEL,
    DEFAULT_REVIEW_CLAUDE,
    DEFAULT_REVIEW_GEMINI,
    DEFAULT_REVIEW_GROK,
    DEFAULT_REVIEW_MINIMAX,
    FRONTIER_MODEL,
    LEGACY_MODEL_ALIASES,
    LEGACY_PROFILE_ALIASES,
    MODEL_CATALOG,
    MODEL_ESCALATION,
    MODEL_PROFILES,
    MODEL_ROLES,
    PREMIUM_RESEARCH_MODEL,
    PREMIUM_REVIEW_CLAUDE,
    PREMIUM_REVIEW_GEMINI,
    PREMIUM_REVIEW_GROK,
    PREMIUM_REVIEW_MINIMAX,
    PROFILE_DEFAULTS,
    SMALL_MODEL,
    ModelSpec,
    accepts_forced_tool_choice,
    escalation_for,
    intelligence_of,
    normalize_model_id,
    normalize_profile_name,
    provider_routing_for,
    resolve_profile_models,
    spec_for,
)
from shared.pipeline_config import REVIEW_PROVIDERS

__all__ = [
    "ADJUDICATOR_MODEL",
    "DEFAULT_CHAMBER_FORECAST_MODEL",
    "DEFAULT_RESEARCH_MODEL",
    "DEFAULT_REVIEW_CLAUDE",
    "DEFAULT_REVIEW_GEMINI",
    "DEFAULT_REVIEW_GROK",
    "DEFAULT_REVIEW_MINIMAX",
    "FRONTIER_MODEL",
    "LEGACY_MODEL_ALIASES",
    "LEGACY_PROFILE_ALIASES",
    "MODEL_CATALOG",
    "MODEL_ESCALATION",
    "MODEL_PROFILES",
    "MODEL_ROLES",
    "PREMIUM_RESEARCH_MODEL",
    "PREMIUM_REVIEW_CLAUDE",
    "PREMIUM_REVIEW_GEMINI",
    "PREMIUM_REVIEW_GROK",
    "PREMIUM_REVIEW_MINIMAX",
    "PROFILE_DEFAULTS",
    "SMALL_MODEL",
    "ModelSpec",
    "accepts_forced_tool_choice",
    "escalation_for",
    "intelligence_of",
    "normalize_model_id",
    "normalize_profile_name",
    "profile_from_options",
    "provider_routing_for",
    "resolve_profile_models",
    "resolve_run_models",
    "spec_for",
]


def profile_from_options(options: Mapping[str, Any] | None = None, *, cheap_mode: Optional[bool] = None) -> str:
    """Resolve the model profile for a run.

    ``model_profile`` wins when it names a profile, old names included; otherwise only ``cheap_mode=False`` means
    premium.
    """
    options = options or {}
    raw_profile = options.get("model_profile")
    if isinstance(raw_profile, str) and raw_profile.strip():
        try:
            normalized = normalize_profile_name(raw_profile)
        except ValueError:
            normalized = None
        if normalized:
            return normalized
    if cheap_mode is None:
        cheap_mode = options.get("cheap_mode")
    return "premium" if cheap_mode is False else "default"


def resolve_run_models(
    options: Mapping[str, Any] | None = None,
    *,
    cheap_mode: Optional[bool] = None,
    research_model: Optional[str] = None,
    review_models: Mapping[str, Optional[str]] | None = None,
) -> Dict[str, str]:
    """Resolve the effective OpenRouter model for every agent role, plus the profile name under ``"profile"``.

    Precedence, weakest first: profile defaults, ``model_overrides``, the per-role keyword arguments.
    """
    options = options or {}
    profile = profile_from_options(options, cheap_mode=cheap_mode)

    overrides = options.get("model_overrides")
    resolved = resolve_profile_models(profile, overrides=overrides if isinstance(overrides, Mapping) else None)

    legacy_overrides = {"primary": research_model or options.get("research_model")}
    for provider in REVIEW_PROVIDERS:
        legacy_overrides[f"review_{provider}"] = (review_models or {}).get(provider) or options.get(f"{provider}_model")
    for role, value in legacy_overrides.items():
        normalized = normalize_model_id(value if isinstance(value, str) else None)
        if normalized:
            resolved[role] = normalized

    resolved["profile"] = profile
    return resolved
