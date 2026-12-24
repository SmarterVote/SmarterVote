// GENERATED FILE -- DO NOT EDIT.
// Source: shared/model_catalog.py
// Regenerate: python scripts/generate_model_catalog_ts.py
//
// The frontend used to keep its own hand-written copy of these facts, which
// drifted onto models the pipeline had already retired. Change the Python
// catalog and re-run the generator instead.

export interface ModelSpec {
  id: string;
  label: string;
  inputPerM: number;
  outputPerM: number;
  cachedInputPerM: number | null;
  contextWindowTokens: number;
  intelligence: number | null;
  maxCompletionTokens: number | null;
}

export const MODEL_CATALOG: Record<string, ModelSpec> = {
  "openai/gpt-6-luna": {
    "id": "openai/gpt-6-luna",
    "label": "GPT-6 Luna",
    "inputPerM": 0.1,
    "outputPerM": 0.5,
    "cachedInputPerM": 0.01,
    "contextWindowTokens": 1050000,
    "intelligence": 24.0,
    "maxCompletionTokens": 128000
  },
  "openai/gpt-6.2-sol": {
    "id": "openai/gpt-6.2-sol",
    "label": "GPT-6.2 Sol",
    "inputPerM": 2.0,
    "outputPerM": 10.0,
    "cachedInputPerM": 0.1,
    "contextWindowTokens": 1050000,
    "intelligence": 54.0,
    "maxCompletionTokens": 128000
  },
  "deepseek/deepseek-v4.1-flash-1214": {
    "id": "deepseek/deepseek-v4.1-flash-1214",
    "label": "DeepSeek V4.1 Flash (12-14)",
    "inputPerM": 0.075,
    "outputPerM": 0.3,
    "cachedInputPerM": 0.0001,
    "contextWindowTokens": 1048576,
    "intelligence": 38.0,
    "maxCompletionTokens": 943718
  },
  "subquadratic/subq-savant-1.5": {
    "id": "subquadratic/subq-savant-1.5",
    "label": "SubQ Savant 1.5",
    "inputPerM": 0.05,
    "outputPerM": 0.25,
    "cachedInputPerM": 0.005,
    "contextWindowTokens": 4194304,
    "intelligence": 37.0,
    "maxCompletionTokens": 32768
  },
  "mistralai/mistral-5-flash": {
    "id": "mistralai/mistral-5-flash",
    "label": "Mistral 5 Flash",
    "inputPerM": 0.105,
    "outputPerM": 0.3,
    "cachedInputPerM": 0.0125,
    "contextWindowTokens": 1048576,
    "intelligence": 37.0,
    "maxCompletionTokens": 262144
  },
  "meta/muse-ember-1.1": {
    "id": "meta/muse-ember-1.1",
    "label": "Muse Ember 1.1",
    "inputPerM": 0.07,
    "outputPerM": 0.35,
    "cachedInputPerM": 0.002,
    "contextWindowTokens": 1048576,
    "intelligence": 37.0,
    "maxCompletionTokens": 943718
  },
  "meta/muse-glimmer-1.5": {
    "id": "meta/muse-glimmer-1.5",
    "label": "Muse Glimmer 1.5",
    "inputPerM": 0.3,
    "outputPerM": 1.2,
    "cachedInputPerM": 0.04,
    "contextWindowTokens": 1048576,
    "intelligence": 31.0,
    "maxCompletionTokens": 943718
  },
  "minimax/minimax-m4": {
    "id": "minimax/minimax-m4",
    "label": "MiniMax M4",
    "inputPerM": 0.8,
    "outputPerM": 3.1,
    "cachedInputPerM": 0.05,
    "contextWindowTokens": 1048576,
    "intelligence": 43.0,
    "maxCompletionTokens": 943718
  },
  "google/gemini-3.1-flash-lite": {
    "id": "google/gemini-3.1-flash-lite",
    "label": "Gemini 3.1 Flash Lite",
    "inputPerM": 0.25,
    "outputPerM": 1.5,
    "cachedInputPerM": 0.025,
    "contextWindowTokens": 1048576,
    "intelligence": null,
    "maxCompletionTokens": 65536
  },
  "google/gemini-helium": {
    "id": "google/gemini-helium",
    "label": "Gemini Helium",
    "inputPerM": 1.5,
    "outputPerM": 7.5,
    "cachedInputPerM": 0.075,
    "contextWindowTokens": 1048576,
    "intelligence": 55.0,
    "maxCompletionTokens": 65536
  },
  "google/gemini-4-neon": {
    "id": "google/gemini-4-neon",
    "label": "Gemini 4 Neon",
    "inputPerM": 3.0,
    "outputPerM": 15.0,
    "cachedInputPerM": 0.15,
    "contextWindowTokens": 1048576,
    "intelligence": 59.0,
    "maxCompletionTokens": 943718
  },
  "anthropic/claude-haiku-5.5": {
    "id": "anthropic/claude-haiku-5.5",
    "label": "Claude Haiku 5.5",
    "inputPerM": 0.1,
    "outputPerM": 0.5,
    "cachedInputPerM": 0.01,
    "contextWindowTokens": 1000000,
    "intelligence": 34.0,
    "maxCompletionTokens": 128000
  },
  "anthropic/claude-sonnet-5.6": {
    "id": "anthropic/claude-sonnet-5.6",
    "label": "Claude Sonnet 5.6",
    "inputPerM": 2.0,
    "outputPerM": 10.0,
    "cachedInputPerM": 0.1,
    "contextWindowTokens": 1000000,
    "intelligence": 59.0,
    "maxCompletionTokens": 128000
  },
  "anthropic/claude-opus-5.6": {
    "id": "anthropic/claude-opus-5.6",
    "label": "Claude Opus 5.6",
    "inputPerM": 4.0,
    "outputPerM": 20.0,
    "cachedInputPerM": 0.2,
    "contextWindowTokens": 1000000,
    "intelligence": 65.0,
    "maxCompletionTokens": 128000
  },
  "x-ai/grok-4.7": {
    "id": "x-ai/grok-4.7",
    "label": "Grok 4.7",
    "inputPerM": 2.0,
    "outputPerM": 6.0,
    "cachedInputPerM": 0.5,
    "contextWindowTokens": 500000,
    "intelligence": 34.0,
    "maxCompletionTokens": 450000
  }
};

/** Display names, including models we have retired but still have runs for. */
export const MODEL_LABELS: Record<string, string> = {
  "openai/gpt-6-luna": "GPT-6 Luna",
  "openai/gpt-6.2-sol": "GPT-6.2 Sol",
  "deepseek/deepseek-v4.1-flash-1214": "DeepSeek V4.1 Flash (12-14)",
  "subquadratic/subq-savant-1.5": "SubQ Savant 1.5",
  "mistralai/mistral-5-flash": "Mistral 5 Flash",
  "meta/muse-ember-1.1": "Muse Ember 1.1",
  "meta/muse-glimmer-1.5": "Muse Glimmer 1.5",
  "minimax/minimax-m4": "MiniMax M4",
  "google/gemini-3.1-flash-lite": "Gemini 3.1 Flash Lite",
  "google/gemini-helium": "Gemini Helium",
  "google/gemini-4-neon": "Gemini 4 Neon",
  "anthropic/claude-haiku-5.5": "Claude Haiku 5.5",
  "anthropic/claude-sonnet-5.6": "Claude Sonnet 5.6",
  "anthropic/claude-opus-5.6": "Claude Opus 5.6",
  "x-ai/grok-4.7": "Grok 4.7",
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
  "nvidia/nemotron-3-ultra-550b-a55b": "Nemotron 3 Ultra"
};

/** Old model IDs mapped onto their current equivalent. */
export const LEGACY_MODEL_ALIASES: Record<string, string> = {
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
  "nemotron-3-ultra": "openai/gpt-6.2-sol"
};

export const MODEL_PROFILES: string[] = [
  "custom",
  "default",
  "premium"
];

export const PROFILE_DEFAULTS: Record<string, Record<string, string>> = {
  "default": {
    "primary": "deepseek/deepseek-v4.1-flash-1214",
    "small": "openai/gpt-6-luna",
    "roster": "deepseek/deepseek-v4.1-flash-1214",
    "image_vision": "google/gemini-3.1-flash-lite",
    "review_claude": "anthropic/claude-haiku-5.5",
    "review_gemini": "google/gemini-helium",
    "review_grok": "x-ai/grok-4.7",
    "review_minimax": "minimax/minimax-m4"
  },
  "premium": {
    "primary": "openai/gpt-6.2-sol",
    "small": "openai/gpt-6-luna",
    "roster": "openai/gpt-6.2-sol",
    "image_vision": "google/gemini-3.1-flash-lite",
    "review_claude": "anthropic/claude-sonnet-5.6",
    "review_gemini": "google/gemini-4-neon",
    "review_grok": "x-ai/grok-4.7",
    "review_minimax": "minimax/minimax-m4"
  }
};

export const DEFAULT_CHAMBER_FORECAST_MODEL = "google/gemini-4-neon";

export type ReviewerKey = "claude" | "gemini" | "grok" | "minimax";

export const REVIEWER_DEFS: {
  key: ReviewerKey;
  name: string;
  options: { value: string; label: string }[];
}[] = [
  {
    "key": "claude",
    "name": "Claude",
    "options": [
      {
        "value": "anthropic/claude-haiku-5.5",
        "label": "Claude Haiku 5.5"
      },
      {
        "value": "anthropic/claude-sonnet-5.6",
        "label": "Claude Sonnet 5.6"
      }
    ]
  },
  {
    "key": "gemini",
    "name": "Gemini",
    "options": [
      {
        "value": "google/gemini-helium",
        "label": "Gemini Helium"
      },
      {
        "value": "google/gemini-4-neon",
        "label": "Gemini 4 Neon"
      }
    ]
  },
  {
    "key": "grok",
    "name": "Grok",
    "options": [
      {
        "value": "x-ai/grok-4.7",
        "label": "Grok 4.7"
      }
    ]
  },
  {
    "key": "minimax",
    "name": "MiniMax",
    "options": [
      {
        "value": "minimax/minimax-m4",
        "label": "MiniMax M4"
      }
    ]
  }
];

export const RESEARCH_MODELS: { value: string; label: string }[] = [
  {
    "value": "",
    "label": "Auto (profile selects)"
  },
  {
    "value": "deepseek/deepseek-v4.1-flash-1214",
    "label": "DeepSeek V4.1 Flash (12-14) (default)"
  },
  {
    "value": "openai/gpt-6.2-sol",
    "label": "GPT-6.2 Sol (premium)"
  }
];

export const DEFAULT_REVIEWER_MODELS: Record<ReviewerKey, string> = {
  "claude": "anthropic/claude-haiku-5.5",
  "gemini": "google/gemini-helium",
  "grok": "x-ai/grok-4.7",
  "minimax": "minimax/minimax-m4"
};
