"""The single source of truth for every model SmarterVote can run.

Nothing else may spell out an OpenRouter model ID. The module lives in
``shared/`` because the races-api container copies only that package.

* **Prices, context windows and completion limits** are provider facts, checked
  against OpenRouter by ``scripts/check_model_catalog.py``. Never edit them from
  memory.
* **Intelligence** is the Artificial Analysis Intelligence Index that OpenRouter
  publishes with each model, checked by the same script. AA re-baselines the
  index from time to time, so refresh every score together and never mix
  versions. Price is not a stand-in for capability.
* **Role assignments** are our judgment, explained where each is made.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Mapping, Optional

# ---------------------------------------------------------------------------
# Roles and profiles
# ---------------------------------------------------------------------------

#: Every job a model is chosen for. ``model_overrides`` is validated against it.
MODEL_ROLES = frozenset(
    {
        "primary",
        "small",
        "roster",
        "image_vision",
        "review_claude",
        "review_gemini",
        "review_grok",
        "review_minimax",
    }
)

#: Two real profiles, plus ``custom`` for a run that overrides roles by hand.
MODEL_PROFILES = frozenset({"default", "premium", "custom"})

#: Retired names still present in queued items and stored run records.
LEGACY_PROFILE_ALIASES: Dict[str, str] = {
    "economy": "default",
    "balanced": "default",
    "quality": "premium",
}


@dataclass(frozen=True)
class ModelSpec:
    """One model, priced per million tokens at its base (short-prompt) tier."""

    id: str
    label: str
    input_per_m: float
    output_per_m: float
    #: ``None`` when the provider offers no cache reads through OpenRouter.
    cached_input_per_m: Optional[float]
    context_window_tokens: int
    #: ``None`` when the current index has no score for the model.
    intelligence: Optional[float]
    max_completion_tokens: Optional[int] = None
    #: False when the provider rejects a ``tool_choice`` that names a function;
    #: the agent loop then asks for its final tool call by instruction. Set from
    #: a live probe: OpenRouter's metadata is wrong for some models.
    forced_tool_choice: bool = True


# Prompt caching: research prompts are about 22-31x larger than completions, so
# cached reads decide the bill more than list price does.
#   * OpenAI, DeepSeek, Mistral, MiniMax and xAI cache a repeated prefix implicitly.
#   * Google and Anthropic do not, so keep them to single-shot calls such as review.
#   * Never send ``cache_control`` to xAI: it suppresses their implicit caching.

#: Curated: a model is here because a role uses it, or because it is on trial
#: through ``model_overrides``. Superseded models live in the alias and label
#: tables below.
MODEL_CATALOG: Dict[str, ModelSpec] = {
    "openai/gpt-6-luna": ModelSpec(
        "openai/gpt-6-luna",
        "GPT-6 Luna",
        0.10,
        0.50,
        0.01,
        1_050_000,
        24.0,
        128_000,
    ),
    "openai/gpt-6.2-sol": ModelSpec(
        "openai/gpt-6.2-sol",
        "GPT-6.2 Sol",
        2.00,
        10.00,
        0.10,
        1_050_000,
        54.0,
        128_000,
    ),
    # Priced at the first host in MODEL_PROVIDER_PREFERENCES, which is what we pay.
    "deepseek/deepseek-v4.1-flash-1214": ModelSpec(
        "deepseek/deepseek-v4.1-flash-1214",
        "DeepSeek V4.1 Flash (12-14)",
        0.075,
        0.30,
        0.0001,
        1_048_576,
        38.0,
        943_718,
    ),
    # On trial for research and small-model work; no role uses these yet.
    "subquadratic/subq-savant-1.5": ModelSpec(
        "subquadratic/subq-savant-1.5",
        "SubQ Savant 1.5",
        0.05,
        0.25,
        0.005,
        4_194_304,
        37.0,
        32_768,
    ),
    "mistralai/mistral-5-flash": ModelSpec(
        "mistralai/mistral-5-flash",
        "Mistral 5 Flash",
        0.105,
        0.30,
        0.0125,
        1_048_576,
        37.0,
        262_144,
    ),
    "meta/muse-ember-1.1": ModelSpec(
        "meta/muse-ember-1.1",
        "Muse Ember 1.1",
        0.07,
        0.35,
        0.002,
        1_048_576,
        37.0,
        943_718,
    ),
    "meta/muse-glimmer-1.5": ModelSpec(
        "meta/muse-glimmer-1.5",
        "Muse Glimmer 1.5",
        0.30,
        1.20,
        0.04,
        1_048_576,
        31.0,
        943_718,
    ),
    "minimax/minimax-m4": ModelSpec(
        "minimax/minimax-m4",
        "MiniMax M4",
        0.80,
        3.10,
        0.05,
        1_048_576,
        43.0,
        943_718,
    ),
    "google/gemini-3.1-flash-lite": ModelSpec(
        "google/gemini-3.1-flash-lite",
        "Gemini 3.1 Flash Lite",
        0.25,
        1.50,
        0.025,
        1_048_576,
        None,
        65_536,
    ),
    "google/gemini-helium": ModelSpec(
        "google/gemini-helium",
        "Gemini Helium",
        1.50,
        7.50,
        0.075,
        1_048_576,
        55.0,
        65_536,
    ),
    "google/gemini-4-neon": ModelSpec(
        "google/gemini-4-neon",
        "Gemini 4 Neon",
        3.00,
        15.00,
        0.15,
        1_048_576,
        59.0,
        943_718,
    ),
    "anthropic/claude-haiku-5.5": ModelSpec(
        "anthropic/claude-haiku-5.5",
        "Claude Haiku 5.5",
        0.10,
        0.50,
        0.01,
        1_000_000,
        34.0,
        128_000,
    ),
    "anthropic/claude-sonnet-5.6": ModelSpec(
        "anthropic/claude-sonnet-5.6",
        "Claude Sonnet 5.6",
        2.00,
        10.00,
        0.10,
        1_000_000,
        59.0,
        128_000,
        forced_tool_choice=False,
    ),
    "anthropic/claude-opus-5.6": ModelSpec(
        "anthropic/claude-opus-5.6",
        "Claude Opus 5.6",
        4.00,
        20.00,
        0.20,
        1_000_000,
        65.0,
        128_000,
        forced_tool_choice=False,
    ),
    # Grok versions sort by decimal: 4.20 is older than 4.3. Trust release dates.
    "x-ai/grok-4.7": ModelSpec(
        "x-ai/grok-4.7",
        "Grok 4.7",
        2.00,
        6.00,
        0.50,
        500_000,
        34.0,
        450_000,
    ),
}


# ---------------------------------------------------------------------------
# Named roles
# ---------------------------------------------------------------------------

#: Research and roster work for the default profile: huge prompts, small outputs.
#: Escalation to the premium model decides the bill more than list price does,
#: so judge a replacement by a paired trial, not by its price.
DEFAULT_RESEARCH_MODEL = "deepseek/deepseek-v4.1-flash-1214"

PREMIUM_RESEARCH_MODEL = "openai/gpt-6.2-sol"

#: Bounded sub-agent work in both profiles. These are long tool loops that
#: re-send a growing prefix, so the model must cache implicitly; Haiku 5.5 has
#: the same list price but does not.
SMALL_MODEL = "openai/gpt-6-luna"

#: Strongest catalogued model. Too dear for tool loops; used for single calls.
FRONTIER_MODEL = "anthropic/claude-opus-5.6"

#: The review panel seats four developers, because models from one lab share
#: blind spots. None of them makes the default research model, so no lab grades
#: its own work there. The Grok and MiniMax seats are owner choices.
DEFAULT_REVIEW_CLAUDE = "anthropic/claude-haiku-5.5"
DEFAULT_REVIEW_GEMINI = "google/gemini-helium"
DEFAULT_REVIEW_GROK = "x-ai/grok-4.7"
DEFAULT_REVIEW_MINIMAX = "minimax/minimax-m4"

PREMIUM_REVIEW_CLAUDE = "anthropic/claude-sonnet-5.6"
PREMIUM_REVIEW_GEMINI = "google/gemini-4-neon"
PREMIUM_REVIEW_GROK = DEFAULT_REVIEW_GROK
PREMIUM_REVIEW_MINIMAX = DEFAULT_REVIEW_MINIMAX

#: The fail-closed gate in front of every roster edit. Pinned, so a profile
#: change cannot move a publish gate, and never the `primary` or `roster` model
#: of any profile, so nothing judges evidence it produced. Re-run
#: ``tests/test_roster_adjudicator_live.py`` before changing it.
ADJUDICATOR_MODEL = "anthropic/claude-haiku-5.5"

#: Second look, used only when every ordinary completeness judgment rejects a
#: structurally valid roster-evidence bundle.
ROSTER_COMPLETENESS_REVIEW_MODEL = FRONTIER_MODEL

#: Chamber-forecast narratives: a few long calls, run by hand.
DEFAULT_CHAMBER_FORECAST_MODEL = PREMIUM_REVIEW_GEMINI

#: Each member estimates every race independently and the published probability
#: is their median (`shared.forecast_math`). Members come from different
#: developers and must honour a forced ``submit_forecast_estimate`` call.
FORECAST_PANEL_MODELS: tuple[str, ...] = (DEFAULT_RESEARCH_MODEL, SMALL_MODEL, DEFAULT_REVIEW_GROK)

#: Drafts chamber narratives from the same computed numbers. Plain JSON, no tools.
CHAMBER_FORECAST_PANEL_MODELS: tuple[str, ...] = (PREMIUM_REVIEW_CLAUDE, PREMIUM_RESEARCH_MODEL, PREMIUM_REVIEW_GROK)

#: Merges the chamber drafts and holds every claim to the computed numbers.
CHAMBER_FORECAST_SYNTHESIS_MODEL = FRONTIER_MODEL

#: Answers structural questions about a candidate photo: how many faces, is it a
#: photograph, is it archival. Validated on 57 hand-labelled images; repeat that
#: dry run before changing it.
DEFAULT_IMAGE_VISION_MODEL = "google/gemini-3.1-flash-lite"


PROFILE_DEFAULTS: Dict[str, Dict[str, str]] = {
    "default": {
        "primary": DEFAULT_RESEARCH_MODEL,
        "small": SMALL_MODEL,
        "roster": DEFAULT_RESEARCH_MODEL,
        "image_vision": DEFAULT_IMAGE_VISION_MODEL,
        "review_claude": DEFAULT_REVIEW_CLAUDE,
        "review_gemini": DEFAULT_REVIEW_GEMINI,
        "review_grok": DEFAULT_REVIEW_GROK,
        "review_minimax": DEFAULT_REVIEW_MINIMAX,
    },
    "premium": {
        "primary": PREMIUM_RESEARCH_MODEL,
        "small": SMALL_MODEL,
        "roster": PREMIUM_RESEARCH_MODEL,
        "image_vision": DEFAULT_IMAGE_VISION_MODEL,
        "review_claude": PREMIUM_REVIEW_CLAUDE,
        "review_gemini": PREMIUM_REVIEW_GEMINI,
        "review_grok": PREMIUM_REVIEW_GROK,
        "review_minimax": PREMIUM_REVIEW_MINIMAX,
    },
}


#: Where a model goes after repeated JSON-parse failures or blocked tool edits.
#: Every edge must climb the intelligence index. The premium research model has
#: no edge: a stalled premium loop fails rather than reaching a frontier price
#: (owner decision, 2026-10-24).
MODEL_ESCALATION: Dict[str, str] = {
    DEFAULT_RESEARCH_MODEL: PREMIUM_RESEARCH_MODEL,
    SMALL_MODEL: PREMIUM_RESEARCH_MODEL,
    "subquadratic/subq-savant-1.5": PREMIUM_RESEARCH_MODEL,
    "mistralai/mistral-5-flash": PREMIUM_RESEARCH_MODEL,
    "meta/muse-ember-1.1": PREMIUM_RESEARCH_MODEL,
    "meta/muse-glimmer-1.5": PREMIUM_RESEARCH_MODEL,
    DEFAULT_REVIEW_CLAUDE: PREMIUM_REVIEW_CLAUDE,
    DEFAULT_REVIEW_GEMINI: PREMIUM_REVIEW_GEMINI,
}


#: OpenRouter hosts to try in order before its own routing takes over. Default
#: routing weighs latency and uptime and once cost ~7x list price on DeepSeek.
#: All three hosts passed a forced tool call and cached a repeated prompt with
#: fallbacks disabled (2026-12-22). Values are bare provider slugs; the catalog
#: price is checked against the first.
MODEL_PROVIDER_PREFERENCES: Dict[str, tuple[str, ...]] = {
    "deepseek/deepseek-v4.1-flash-1214": ("cloudflare", "doubleword", "deepinfra"),
}

#: Bare names and superseded models, each mapped to a catalogued model so that
#: replaying an old run resolves to something real.
LEGACY_MODEL_ALIASES: Dict[str, str] = {
    "gpt-6-luna": "openai/gpt-6-luna",
    "gpt-6.2-sol": "openai/gpt-6.2-sol",
    "deepseek-v4.1-flash-1214": "deepseek/deepseek-v4.1-flash-1214",
    "subq-savant-1.5": "subquadratic/subq-savant-1.5",
    "mistral-5-flash": "mistralai/mistral-5-flash",
    "muse-ember-1.1": "meta/muse-ember-1.1",
    "muse-glimmer-1.5": "meta/muse-glimmer-1.5",
    "minimax-m4": "minimax/minimax-m4",
    "gemini-3.1-flash-lite": "google/gemini-3.1-flash-lite",
    "gemini-helium": "google/gemini-helium",
    "gemini-4-neon": "google/gemini-4-neon",
    "claude-haiku-5.5": "anthropic/claude-haiku-5.5",
    "claude-sonnet-5.6": "anthropic/claude-sonnet-5.6",
    "claude-opus-5.6": "anthropic/claude-opus-5.6",
    "grok-4.7": "x-ai/grok-4.7",
    "openai/gpt-6.1-sol": "openai/gpt-6.2-sol",
    "openai/gpt-6-sol": "openai/gpt-6.2-sol",
    "openai/gpt-5.6-sol": "openai/gpt-6.2-sol",
    "openai/gpt-5.6-terra": "openai/gpt-6.2-sol",
    "openai/gpt-5.6-luna": "openai/gpt-6-luna",
    "anthropic/claude-opus-5.5": "anthropic/claude-opus-5.6",
    "anthropic/claude-opus-5": "anthropic/claude-opus-5.6",
    "anthropic/claude-sonnet-5.5": "anthropic/claude-sonnet-5.6",
    "anthropic/claude-sonnet-5": "anthropic/claude-sonnet-5.6",
    "anthropic/claude-haiku-4.5": "anthropic/claude-haiku-5.5",
    "google/gemini-4-argon": "google/gemini-4-neon",
    "google/gemini-3.8-flash": "google/gemini-helium",
    "google/gemini-3.7-flash": "google/gemini-helium",
    "google/gemini-3.6-flash": "google/gemini-helium",
    "google/gemini-3.5-flash-lite": "google/gemini-3.1-flash-lite",
    "x-ai/grok-4.6": "x-ai/grok-4.7",
    "x-ai/grok-4.5": "x-ai/grok-4.7",
    "x-ai/grok-4.3": "x-ai/grok-4.7",
    "deepseek/deepseek-v4.1-flash-1017": "deepseek/deepseek-v4.1-flash-1214",
    "deepseek/deepseek-v4.1-flash": "deepseek/deepseek-v4.1-flash-1214",
    "deepseek/deepseek-v4-flash-0731": "deepseek/deepseek-v4.1-flash-1214",
    "gpt-5.6-luna": "openai/gpt-6-luna",
    "gpt-5.6-terra": "openai/gpt-6.2-sol",
    "gpt-5.6-sol": "openai/gpt-6.2-sol",
    "deepseek-v4-flash-0731": "deepseek/deepseek-v4.1-flash-1214",
    "deepseek-v4.1-flash": "deepseek/deepseek-v4.1-flash-1214",
    "deepseek-v4.1-flash-1017": "deepseek/deepseek-v4.1-flash-1214",
    "gpt-6-sol": "openai/gpt-6.2-sol",
    "gpt-6.1-sol": "openai/gpt-6.2-sol",
    "claude-haiku-4-5-20251001": "anthropic/claude-haiku-5.5",
    "claude-sonnet-5": "anthropic/claude-sonnet-5.6",
    "claude-sonnet-5.5": "anthropic/claude-sonnet-5.6",
    "claude-opus-5": "anthropic/claude-opus-5.6",
    "claude-opus-5.5": "anthropic/claude-opus-5.6",
    "gemini-4-argon": "google/gemini-4-neon",
    "gemini-3.5-flash-lite": "google/gemini-3.1-flash-lite",
    "gemini-3.6-flash": "google/gemini-helium",
    "gemini-3.7-flash": "google/gemini-helium",
    "gemini-3.8-flash": "google/gemini-helium",
    "grok-4.3": "x-ai/grok-4.7",
    "grok-4.5": "x-ai/grok-4.7",
    "grok-4.6": "x-ai/grok-4.7",
    "openai/gpt-5.4": "openai/gpt-6.2-sol",
    "openai/gpt-5.4-mini": "openai/gpt-6-luna",
    "openai/gpt-5-nano": "openai/gpt-6-luna",
    "gpt-5.4": "openai/gpt-6.2-sol",
    "gpt-5.4-mini": "openai/gpt-6-luna",
    "gpt-5-nano": "openai/gpt-6-luna",
    "deepseek/deepseek-v4-flash": "deepseek/deepseek-v4.1-flash-1214",
    "deepseek/deepseek-v4-pro": "deepseek/deepseek-v4.1-flash-1214",
    "deepseek-v4-pro": "deepseek/deepseek-v4.1-flash-1214",
    "deepseek-v4-flash": "deepseek/deepseek-v4.1-flash-1214",
    "deepseek/deepseek-chat-v3-0324": "deepseek/deepseek-v4.1-flash-1214",
    "deepseek-v3-0324": "deepseek/deepseek-v4.1-flash-1214",
    "anthropic/claude-sonnet-4.6": "anthropic/claude-sonnet-5.6",
    "claude-sonnet-4-6": "anthropic/claude-sonnet-5.6",
    "claude-3-5-sonnet-20241022": "anthropic/claude-sonnet-5.6",
    "claude-3-haiku-20240307": "anthropic/claude-haiku-5.5",
    "google/gemini-3.1-pro-preview": "google/gemini-helium",
    "gemini-3.1-pro-preview": "google/gemini-helium",
    "google/gemini-3-flash-preview": "google/gemini-helium",
    "gemini-3-flash-preview": "google/gemini-helium",
    "google/gemini-3.5-flash": "google/gemini-helium",
    "gemini-3.5-flash": "google/gemini-helium",
    "google/gemini-2.5-flash": "google/gemini-3.1-flash-lite",
    "gemini-2.5-flash": "google/gemini-3.1-flash-lite",
    "google/gemini-3.1-flash-lite-preview": "google/gemini-3.1-flash-lite",
    "gemini-3.1-flash-lite-preview": "google/gemini-3.1-flash-lite",
    "x-ai/grok-4.20": "x-ai/grok-4.7",
    "grok-4.20-0309-reasoning": "x-ai/grok-4.7",
    "grok-4-1-fast-non-reasoning": "x-ai/grok-4.7",
    "grok-3-mini": "x-ai/grok-4.7",
    "nvidia/nemotron-3-super-120b-a12b": "deepseek/deepseek-v4.1-flash-1214",
    "nvidia/nemotron-3-ultra-550b-a55b": "openai/gpt-6.2-sol",
    "nemotron-3-super": "deepseek/deepseek-v4.1-flash-1214",
    "nemotron-3-ultra": "openai/gpt-6.2-sol",
}


#: Display names for models we no longer run, so a stored run renders as the
#: model it actually used. Never resolve a new run onto one of these.
RETIRED_MODEL_LABELS: Dict[str, str] = {
    "openai/gpt-6.1-sol": "GPT-6.1 Sol",
    "openai/gpt-6-sol": "GPT-6 Sol",
    "openai/gpt-5.6-luna": "GPT-5.6 Luna",
    "openai/gpt-5.6-terra": "GPT-5.6 Terra",
    "openai/gpt-5.6-sol": "GPT-5.6 Sol",
    "anthropic/claude-opus-5.5": "Claude Opus 5.5",
    "anthropic/claude-sonnet-5.5": "Claude Sonnet 5.5",
    "anthropic/claude-opus-5": "Claude Opus 5",
    "anthropic/claude-sonnet-5": "Claude Sonnet 5",
    "anthropic/claude-haiku-4.5": "Claude Haiku 4.5",
    "google/gemini-4-argon": "Gemini 4 Argon",
    "google/gemini-3.8-flash": "Gemini 3.8 Flash",
    "google/gemini-3.7-flash": "Gemini 3.7 Flash",
    "google/gemini-3.6-flash": "Gemini 3.6 Flash",
    "google/gemini-3.5-flash-lite": "Gemini 3.5 Flash Lite",
    "x-ai/grok-4.6": "Grok 4.6",
    "x-ai/grok-4.5": "Grok 4.5",
    "x-ai/grok-4.3": "Grok 4.3",
    "deepseek/deepseek-v4.1-flash-1017": "DeepSeek V4.1 Flash (10-17)",
    "deepseek/deepseek-v4.1-flash": "DeepSeek V4.1 Flash",
    "deepseek/deepseek-v4-flash-0731": "DeepSeek V4 Flash (07-31)",
    "openai/gpt-5.4": "GPT-5.4",
    "openai/gpt-5.4-mini": "GPT-5.4 Mini",
    "openai/gpt-5-nano": "GPT-5 Nano",
    "anthropic/claude-sonnet-4.6": "Claude Sonnet 4.6",
    "google/gemini-3-flash-preview": "Gemini 3 Flash (Preview)",
    "google/gemini-3.1-pro-preview": "Gemini 3.1 Pro (Preview)",
    "google/gemini-3.1-flash-lite-preview": "Gemini 3.1 Flash Lite (Preview)",
    "google/gemini-3.5-flash": "Gemini 3.5 Flash",
    "google/gemini-2.5-flash": "Gemini 2.5 Flash",
    "x-ai/grok-4.20": "Grok 4.20",
    "deepseek/deepseek-v4-flash": "DeepSeek V4 Flash",
    "deepseek/deepseek-v4-pro": "DeepSeek V4 Pro",
    "deepseek/deepseek-chat-v3-0324": "DeepSeek V3 0324",
    "nvidia/nemotron-3-super-120b-a12b": "Nemotron 3 Super",
    "nvidia/nemotron-3-ultra-550b-a55b": "Nemotron 3 Ultra",
}


# ---------------------------------------------------------------------------
# Resolution helpers
# ---------------------------------------------------------------------------


def normalize_model_id(model: Optional[str]) -> Optional[str]:
    """Return the OpenRouter model ID for a legacy or canonical model string."""
    if model is None:
        return None
    value = str(model).strip()
    if not value:
        return None
    return LEGACY_MODEL_ALIASES.get(value, value)


def normalize_profile_name(profile: Optional[str]) -> Optional[str]:
    """Map a profile name — current or retired — onto a current one.

    Returns ``None`` for ``None`` so callers can distinguish "not requested"
    from "requested and invalid"; raises for a name that was never valid.
    """
    if profile is None:
        return None
    value = str(profile).strip().lower()
    if not value:
        return None
    value = LEGACY_PROFILE_ALIASES.get(value, value)
    if value not in MODEL_PROFILES:
        raise ValueError("model_profile must be one of: default, premium, custom")
    return value


def label_for(model: Optional[str]) -> str:
    """Return a display name for any model string we have ever run.

    Current models come from the catalog, retired ones from
    :data:`RETIRED_MODEL_LABELS`. A historical run renders as the model it
    actually used, never as whatever replaced it.
    """
    value = str(model or "").strip()
    if not value:
        return ""
    spec = MODEL_CATALOG.get(value)
    if spec:
        return spec.label
    retired = RETIRED_MODEL_LABELS.get(value)
    if retired:
        return retired
    aliased = LEGACY_MODEL_ALIASES.get(value)
    if aliased and aliased in MODEL_CATALOG:
        return MODEL_CATALOG[aliased].label
    return value


def spec_for(model: Optional[str]) -> Optional[ModelSpec]:
    """Return the catalog entry for a model string, or ``None`` if unknown."""
    normalized = normalize_model_id(model)
    return MODEL_CATALOG.get(normalized) if normalized else None


def intelligence_of(model: Optional[str]) -> Optional[float]:
    """Return a model's intelligence index, or ``None`` if it is not catalogued."""
    spec = spec_for(model)
    return spec.intelligence if spec else None


def accepts_forced_tool_choice(model: Optional[str]) -> bool:
    """Whether *model* honours a ``tool_choice`` that forces a named function.

    An uncatalogued model is assumed to, which keeps today's request shape for
    anything we have not probed.
    """
    spec = spec_for(model)
    return spec.forced_tool_choice if spec else True


def escalation_for(model: Optional[str]) -> Optional[str]:
    """Return the model to climb to when *model* stalls, if there is one."""
    normalized = normalize_model_id(model)
    return MODEL_ESCALATION.get(normalized) if normalized else None


def provider_routing_for(model: Optional[str]) -> Optional[Dict[str, object]]:
    """Return the OpenRouter ``provider`` request object for *model*, if it has a preference."""
    normalized = normalize_model_id(model)
    order = MODEL_PROVIDER_PREFERENCES.get(normalized) if normalized else None
    if not order:
        return None
    return {"order": list(order), "allow_fallbacks": True}


def resolve_profile_models(
    profile: Optional[str] = None,
    *,
    overrides: Mapping[str, str] | None = None,
) -> Dict[str, str]:
    """Return ``{role: model_id}`` for *profile*, with per-role overrides applied.

    ``custom`` resolves from ``default`` and expects overrides to do the rest.
    """
    resolved_profile = normalize_profile_name(profile) or "default"
    base = "default" if resolved_profile == "custom" else resolved_profile
    models = dict(PROFILE_DEFAULTS[base])
    for role, value in (overrides or {}).items():
        if str(role) not in MODEL_ROLES:
            raise ValueError(f"Unknown model_overrides role: {role}")
        normalized = normalize_model_id(value if isinstance(value, str) else None)
        if normalized:
            models[str(role)] = normalized
    return models
