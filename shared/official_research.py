"""Issue research on sitting officials: document contract, issue scope, steps and publish gate.

Mirrors ``web/src/lib/officials/research-types.ts``; change both together. The
document reuses the race models for stances, sources, reviews and grades, so an
official's page and a candidate's page read the same. Drafts add internal keys
(``pipeline_state``, ``agent_metrics``) that :func:`assert_publishable` drops.
"""

from __future__ import annotations

import re
from typing import Any, Dict, FrozenSet, List, Literal, Mapping, Optional, Sequence, Union

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from shared.models import AgentReview, CanonicalIssue, IssueStance, Source, ValidationGrade
from shared.officials import SLUG_PATTERN, OfficialOffice, _iso_date
from shared.state_officials import StateOfficeKind
from shared.text_quality import NO_POSITION_MARKER, is_placeholder_text

MAX_SLUG_LENGTH = 120


def validate_official_slug(slug: Any) -> str:
    """Return *slug* when it is safe as a file name, else raise ValueError.

    ``fullmatch``, because ``$`` alone also accepts a trailing newline.
    """
    if not isinstance(slug, str) or len(slug) > MAX_SLUG_LENGTH or not re.fullmatch(SLUG_PATTERN[1:-1], slug):
        raise ValueError(f"Invalid official slug {slug!r}")
    return slug


# ---------------------------------------------------------------------------
# Document
# ---------------------------------------------------------------------------


class OfficialAction(BaseModel):
    """One documented act in office: a vote, order, budget, ruling or program."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    date: Optional[str]
    issue: Optional[CanonicalIssue]
    sources: List[Source] = Field(min_length=1)

    _date = field_validator("date")(_iso_date)


class OfficialResearchDocument(BaseModel):
    """Published to ``officials/<slug>.json``."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["official_research.v1"]
    slug: str
    name: str = Field(min_length=1)
    office_label: str = Field(min_length=1)
    updated_utc: str = Field(min_length=1)
    summary: str
    summary_sources: List[Source]
    issues: Dict[CanonicalIssue, IssueStance]
    issues_not_applicable: List[CanonicalIssue]
    actions: List[OfficialAction]
    reviews: List[AgentReview]
    validation_grade: Optional[ValidationGrade]

    _slug = field_validator("slug")(validate_official_slug)

    @model_validator(mode="after")
    def _scope_is_disjoint(self) -> "OfficialResearchDocument":
        both = set(self.issues) & set(self.issues_not_applicable)
        if both:
            raise ValueError(f"issues both researched and not applicable: {sorted(i.value for i in both)}")
        if len(set(self.issues_not_applicable)) != len(self.issues_not_applicable):
            raise ValueError("issues_not_applicable repeats an issue")
        return self


#: Draft-only keys. They match the web deploy's PRIVATE_KEYS, a second line of defence.
INTERNAL_DRAFT_KEYS = ("pipeline_state", "agent_metrics")


# ---------------------------------------------------------------------------
# Which issues an office has power over
# ---------------------------------------------------------------------------

_I = CanonicalIssue
_ALL: FrozenSet[CanonicalIssue] = frozenset(CanonicalIssue)
_STATE_LAWMAKING = _ALL - {_I.FOREIGN_POLICY}
_MONEY = frozenset({_I.ECONOMY, _I.LOCAL_ISSUES})
_COUNTY_GOVERNING = frozenset({_I.ECONOMY, _I.HEALTHCARE, _I.CLIMATE_ENERGY, _I.LOCAL_ISSUES})
_CITY_GOVERNING = frozenset({_I.ECONOMY, _I.CLIMATE_ENERGY, _I.IMMIGRATION, _I.CIVIL_RIGHTS_EQUALITY, _I.LOCAL_ISSUES})
_RECORDS_AND_ELECTIONS = frozenset({_I.ELECTION_POLICY, _I.LOCAL_ISSUES})
_LOCAL_ONLY = frozenset({_I.LOCAL_ISSUES})

OfficeKind = Union[OfficialOffice, StateOfficeKind]

#: Judges are covered by background, record and notable rulings only. Judicial
#: ethics rules limit what they may say about issues, so any "position" would
#: be our inference from a ruling. No issue is ever researched for them.
JUDGE_OFFICES: FrozenSet[OfficeKind] = frozenset(
    {
        StateOfficeKind.SUPREME_COURT,
        StateOfficeKind.APPEALS_COURT,
        StateOfficeKind.TRIAL_COURT,
        StateOfficeKind.LIMITED_COURT,
    }
)

#: Issues each office can act on in most states. Powers vary by state; this
#: errs towards fewer issues, because an issue outside the office's power costs
#: money and invites guesses.
ISSUE_SCOPE: Dict[OfficeKind, FrozenSet[CanonicalIssue]] = {
    OfficialOffice.PRESIDENT: _ALL,
    OfficialOffice.VICE_PRESIDENT: _ALL,
    OfficialOffice.US_SENATE: _ALL,
    OfficialOffice.US_HOUSE: _ALL,
    OfficialOffice.GOVERNOR: _STATE_LAWMAKING,
    StateOfficeKind.LIEUTENANT_GOVERNOR: _STATE_LAWMAKING,
    StateOfficeKind.ATTORNEY_GENERAL: _STATE_LAWMAKING - {_I.EDUCATION, _I.LOCAL_ISSUES},
    StateOfficeKind.SECRETARY_OF_STATE: frozenset({_I.ELECTION_POLICY, _I.ECONOMY}),
    StateOfficeKind.TREASURER: frozenset({_I.ECONOMY}),
    StateOfficeKind.AUDITOR: frozenset({_I.ECONOMY}),
    # Land, agriculture, insurance, labor and school commissioners share this kind.
    StateOfficeKind.OTHER_STATE_EXECUTIVE: frozenset(
        {_I.ECONOMY, _I.CLIMATE_ENERGY, _I.HEALTHCARE, _I.EDUCATION, _I.LOCAL_ISSUES}
    ),
    StateOfficeKind.STATE_SENATE: _STATE_LAWMAKING,
    StateOfficeKind.STATE_HOUSE: _STATE_LAWMAKING,
    StateOfficeKind.SUPREME_COURT: frozenset(),
    StateOfficeKind.APPEALS_COURT: frozenset(),
    StateOfficeKind.TRIAL_COURT: frozenset(),
    StateOfficeKind.LIMITED_COURT: frozenset(),
    StateOfficeKind.PROSECUTOR: frozenset(
        {
            _I.FIREARMS_SECOND_AMENDMENT,
            _I.IMMIGRATION,
            _I.CIVIL_RIGHTS_EQUALITY,
            _I.ABORTION_REPRODUCTIVE_HEALTH,
            _I.LOCAL_ISSUES,
        }
    ),
    StateOfficeKind.COUNTY_EXECUTIVE: _COUNTY_GOVERNING,
    StateOfficeKind.COUNTY_LEGISLATOR: _COUNTY_GOVERNING,
    StateOfficeKind.SHERIFF: frozenset(
        {_I.FIREARMS_SECOND_AMENDMENT, _I.IMMIGRATION, _I.CIVIL_RIGHTS_EQUALITY, _I.LOCAL_ISSUES}
    ),
    StateOfficeKind.COUNTY_CLERK: _RECORDS_AND_ELECTIONS,
    StateOfficeKind.COURT_CLERK: _LOCAL_ONLY,
    StateOfficeKind.ASSESSOR: _MONEY,
    StateOfficeKind.COLLECTOR: _MONEY,
    StateOfficeKind.COUNTY_TREASURER: _MONEY,
    StateOfficeKind.CORONER: frozenset({_I.HEALTHCARE, _I.LOCAL_ISSUES}),
    StateOfficeKind.SURVEYOR: _LOCAL_ONLY,
    StateOfficeKind.CONSTABLE: frozenset({_I.CIVIL_RIGHTS_EQUALITY, _I.LOCAL_ISSUES}),
    StateOfficeKind.OTHER_COUNTY: _LOCAL_ONLY,
    StateOfficeKind.MAYOR: _CITY_GOVERNING,
    StateOfficeKind.CITY_COUNCIL: _CITY_GOVERNING,
    StateOfficeKind.CITY_CLERK: _RECORDS_AND_ELECTIONS,
    StateOfficeKind.CITY_TREASURER: _MONEY,
    StateOfficeKind.CITY_ATTORNEY: frozenset({_I.CIVIL_RIGHTS_EQUALITY, _I.LOCAL_ISSUES}),
    StateOfficeKind.OTHER_MUNICIPAL: _LOCAL_ONLY,
    StateOfficeKind.SCHOOL_BOARD: frozenset({_I.EDUCATION, _I.CIVIL_RIGHTS_EQUALITY, _I.LOCAL_ISSUES}),
}


def office_kind(value: Any) -> OfficeKind:
    """The office enum member for a stored value such as ``"sheriff"``."""
    try:
        return OfficialOffice(value)
    except ValueError:
        return StateOfficeKind(value)


#: Court staff and prosecutors can sit in the judicial branch without being judges.
_NOT_JUDGES = frozenset({StateOfficeKind.COURT_CLERK, StateOfficeKind.PROSECUTOR})


def is_judge(office: Any, branch: Optional[str] = None) -> bool:
    """Whether judicial rules apply. An unusual title in the judicial branch counts as a judge."""
    kind = office_kind(office)
    return kind in JUDGE_OFFICES or (str(getattr(branch, "value", branch)) == "judicial" and kind not in _NOT_JUDGES)


def issues_in_scope(office: Any, branch: Optional[str] = None) -> List[CanonicalIssue]:
    """Issues to research, in canonical order."""
    if is_judge(office, branch):
        return []
    scope = ISSUE_SCOPE[office_kind(office)]
    return [issue for issue in CanonicalIssue if issue in scope]


def issues_out_of_scope(office: Any, branch: Optional[str] = None) -> List[CanonicalIssue]:
    scope = set(issues_in_scope(office, branch))
    return [issue for issue in CanonicalIssue if issue not in scope]


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------

#: ``identity`` is free (page fetches only) and always runs first.
OFFICIAL_STEPS = ("identity", "summary", "actions", "issues", "review", "iteration")


def normalize_official_steps(steps: Optional[Sequence[str]]) -> List[str]:
    """Validate an explicit step list and return it in run order, with ``identity`` first."""
    requested = list(steps or [])
    if not requested:
        raise ValueError(f"steps must be a non-empty list from {list(OFFICIAL_STEPS)}")
    unknown = [step for step in requested if step not in OFFICIAL_STEPS]
    if unknown:
        raise ValueError(f"unknown steps {unknown}; valid steps are {list(OFFICIAL_STEPS)}")
    for step in ("issues", "iteration"):
        if step in requested and "review" not in requested:
            raise ValueError(f"'{step}' requires 'review': unreviewed research cannot be published")
    return [step for step in OFFICIAL_STEPS if step == "identity" or step in requested]


# ---------------------------------------------------------------------------
# Publish gate
# ---------------------------------------------------------------------------


class NotPublishable(ValueError):
    """What blocks publishing a draft, in words an admin can be shown."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _check_stance(issue: CanonicalIssue, stance: IssueStance) -> None:
    text = stance.stance.strip()
    if text == NO_POSITION_MARKER:
        if stance.research_audit is None or stance.research_audit.status != "completed":
            raise NotPublishable(f"{issue.value}: no position is recorded but the research did not complete")
        return
    if not text or is_placeholder_text(text):
        raise NotPublishable(f"{issue.value}: placeholder text {text!r}")
    if not stance.sources:
        raise NotPublishable(f"{issue.value}: a stance needs at least one source")


def assert_publishable(draft: Mapping[str, Any], slug: str) -> OfficialResearchDocument:
    """Return the public document for *draft*, or raise NotPublishable saying what blocks it.

    The race gate's rules, and two stricter ones: a passing grade must exist,
    and every canonical issue must be either researched or marked out of scope.
    """
    validate_official_slug(slug)
    if not isinstance(draft, Mapping):
        raise NotPublishable("Draft is not a JSON object")
    if draft.get("slug") != slug:
        raise NotPublishable(f"Draft slug {draft.get('slug')!r} does not match {slug!r}")
    state = draft.get("pipeline_state")
    if not isinstance(state, Mapping) or state.get("complete") is not True:
        raise NotPublishable("Draft is incomplete: a run has not finished every step")
    try:
        document = OfficialResearchDocument.model_validate(
            {key: value for key, value in draft.items() if key not in INTERNAL_DRAFT_KEYS}
        )
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(map(str, first["loc"]))
        raise NotPublishable(f"Draft does not match the schema: {where}: {first['msg']}") from exc
    if not document.summary.strip() or is_placeholder_text(document.summary):
        raise NotPublishable("Draft has no summary")
    if not document.summary_sources:
        raise NotPublishable("Draft summary has no sources")
    missing = set(CanonicalIssue) - set(document.issues) - set(document.issues_not_applicable)
    if missing:
        raise NotPublishable(f"Issues neither researched nor out of scope: {sorted(i.value for i in missing)}")
    for issue, stance in document.issues.items():
        _check_stance(issue, stance)
    errors = [flag for review in document.reviews for flag in review.flags if flag.severity == "error" and not flag.stale]
    if errors:
        raise NotPublishable(f"{len(errors)} unresolved review error(s), first: {errors[0].field}: {errors[0].concern}")
    if document.validation_grade is None or not document.validation_grade.passed:
        raise NotPublishable("Draft has not passed review")
    return document
