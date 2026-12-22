"""
SmarterVote shared schema package.
Contains Pydantic models used across pipeline and services.
"""

from .models import (
    LEGACY_ISSUE_NAMES,
    AgentReview,
    Candidate,
    CandidateLink,
    CandidateRosterSource,
    CanonicalIssue,
    CareerEntry,
    ConfidenceLevel,
    ContestStage,
    EducationEntry,
    IssueStance,
    RaceIdentityBrief,
    RaceJSON,
    ReviewFlag,
    RosterSourceType,
    RunAudit,
    Source,
    SourceType,
)

#: Keep in step with ``version`` in ``shared/pyproject.toml``. Unrelated to ``RaceJSON.schema_version``,
#: which moves only with a data migration.
__version__ = "0.4.0"
__all__ = [
    "AgentReview",
    "Candidate",
    "CandidateLink",
    "CandidateRosterSource",
    "CanonicalIssue",
    "CareerEntry",
    "ConfidenceLevel",
    "ContestStage",
    "EducationEntry",
    "IssueStance",
    "LEGACY_ISSUE_NAMES",
    "RaceJSON",
    "RaceIdentityBrief",
    "ReviewFlag",
    "RosterSourceType",
    "RunAudit",
    "Source",
    "SourceType",
]
