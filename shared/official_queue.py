"""Options of one queued officials-research job, checked by both the API and the worker."""

from __future__ import annotations

import re
from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from shared.official_research import normalize_official_steps

#: Officials per request. Small on purpose: check results before continuing.
MAX_OFFICIALS_PER_BATCH = 10


class OfficialRunOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    steps: List[str]
    #: Most the whole batch may spend; every item of a batch carries the same value.
    max_usd: float = Field(gt=0, le=1000, allow_inf_nan=False)
    max_usd_per_official: float = Field(gt=0, le=1000, allow_inf_nan=False)
    fresh: bool = False
    baseline_race_id: Optional[str] = None

    _steps = field_validator("steps")(normalize_official_steps)

    @field_validator("baseline_race_id")
    @classmethod
    def _race_id(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,99}", value):
            raise ValueError(f"invalid race id {value!r}")
        return value
