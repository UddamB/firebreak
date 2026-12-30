"""Domain types.

Two families live here. *Environment facts* (Evidence, Change, AppliedAction, ...) are only ever
produced by code. *Model outputs* (Triage, Diagnosis, Critique, ...) are the structured-output
schemas the LLM fills in. Keeping them apart is what lets the guardrails check one against the
other: a model can cite evidence, but it can never create any.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field

# --------------------------------------------------------------------------------------
# Environment facts
# --------------------------------------------------------------------------------------


class Alert(BaseModel):
    service: str
    metric: str
    unit: str
    threshold: float
    value: float
    title: str
    description: str


class ChangeKind(StrEnum):
    DEPLOY = "deploy"
    FLAG = "flag"
    JOB = "job"
    CERTIFICATE = "certificate"


class Change(BaseModel):
    """Something that changed in production: a deploy, a flag flip, a job start, a cert expiry."""

    id: str
    kind: ChangeKind
    service: str
    at_min: float = Field(description="Minutes relative to the alert firing; negative is before.")
    title: str
    author: str
    detail: str = Field(description="Diff or configuration, only visible after inspection.")


class ActionKind(StrEnum):
    ROLLBACK_DEPLOY = "rollback_deploy"
    DISABLE_FLAG = "disable_flag"
    PAUSE_JOB = "pause_job"
    ROTATE_CERTIFICATE = "rotate_certificate"
    RESTART_SERVICE = "restart_service"
    SCALE_OUT = "scale_out"


class AppliedAction(BaseModel):
    kind: ActionKind
    target: str
    at_min: float


class Series(BaseModel):
    metric: str
    service: str
    unit: str
    points: list[tuple[float, float]]
    baseline: float
    current: float
    threshold: float | None = None


class Evidence(BaseModel):
    """One observation returned by a tool. The ID is minted in code, never by a model."""

    id: str
    kind: Literal["metric", "log", "change", "topology", "runbook", "outcome"]
    tool: str
    service: str
    title: str
    summary: str
    abnormal: bool = False
    onset_min: float | None = None
    change: Change | None = None
    series: Series | None = None

    def digest(self) -> dict[str, object]:
        """The compact view shown to models: no raw points, no undisclosed detail."""
        out: dict[str, object] = {
            "id": self.id,
            "kind": self.kind,
            "service": self.service,
            "title": self.title,
            "summary": self.summary,
            "abnormal": self.abnormal,
        }
        if self.onset_min is not None:
            out["onset_min"] = self.onset_min
        if self.change is not None:
            out["change_id"] = self.change.id
            out["change_kind"] = self.change.kind.value
            out["change_at_min"] = self.change.at_min
        return out


# --------------------------------------------------------------------------------------
# Model outputs. No dict-typed fields: JSON-schema modes can silently return them empty.
# --------------------------------------------------------------------------------------


class Specialist(StrEnum):
    METRICS = "metrics"
    LOGS = "logs"
    CHANGES = "changes"
    RUNBOOKS = "runbooks"


class Severity(StrEnum):
    SEV1 = "SEV1"
    SEV2 = "SEV2"
    SEV3 = "SEV3"


class InvestigationTask(BaseModel):
    specialist: Specialist
    question: str = Field(description="One specific, answerable question for this specialist.")


class Triage(BaseModel):
    """Severity call and the first set of questions."""

    severity: Severity
    customer_impact: str = Field(description="One sentence, in customer terms.")
    tasks: list[InvestigationTask] = Field(description="One task per specialist worth sending.")


class Finding(BaseModel):
    claim: str
    evidence_ids: list[str] = Field(description="IDs of evidence that supports this claim.")


class SpecialistReport(BaseModel):
    """What a specialist concluded, with citations."""

    summary: str = Field(description="Two sentences at most.")
    findings: list[Finding]
    gaps: list[str] = Field(description="What was not checked and might matter.")


class Hypothesis(BaseModel):
    title: str = Field(description="The root cause in one line.")
    service: str = Field(description="Service where the fault originates.")
    change_id: str | None = Field(description="ID of the triggering change, or null if unknown.")
    mechanism: str = Field(description="How the trigger produces the observed symptoms.")
    confidence: float = Field(description="0 to 1. Above 0.8 needs a trigger and a mechanism.")
    supporting: list[str] = Field(description="Evidence IDs that support this.")
    contradicting: list[str] = Field(description="Evidence IDs that count against this.")


class Diagnosis(BaseModel):
    """Competing explanations, strongest first."""

    hypotheses: list[Hypothesis]


class Critique(BaseModel):
    """An adversarial review of the leading hypothesis."""

    verdict: Literal["accept", "needs_evidence"]
    reasoning: str = Field(description="Two sentences at most.")
    follow_ups: list[InvestigationTask] = Field(description="Empty when the verdict is accept.")


class RemediationOption(BaseModel):
    kind: ActionKind
    target: str = Field(description="Change ID for change-based actions, else a service name.")
    rationale: str
    expected_effect: str


class RemediationPlan(BaseModel):
    """Candidate actions, recommended first."""

    options: list[RemediationOption]


class ActionItem(BaseModel):
    title: str
    priority: Literal["P0", "P1", "P2"]


class Retrospective(BaseModel):
    """The written part of the postmortem. The timeline is assembled in code."""

    title: str
    summary: str
    root_cause: str
    contributing_factors: list[str]
    action_items: list[ActionItem]


# --------------------------------------------------------------------------------------
# Assembled by code from the above
# --------------------------------------------------------------------------------------


class RiskAssessment(BaseModel):
    tier: Literal["low", "medium", "high"]
    reversible: bool
    reasons: list[str]


class ReviewedOption(BaseModel):
    """A remediation option that passed policy, with its computed risk."""

    id: str
    option: RemediationOption
    label: str
    risk: RiskAssessment


class Decision(BaseModel):
    """What the human on call decided at the approval gate."""

    action: Literal["approve", "investigate", "take_over"]
    option_id: str | None = None
    note: str = ""


class Verification(BaseModel):
    status: Literal["resolved", "relapsed", "unresolved"]
    summary: str
    value: float
    threshold: float


class TimelineEntry(BaseModel):
    at_min: float
    label: str
    kind: Literal["change", "symptom", "alert", "action", "outcome"]


class Postmortem(BaseModel):
    severity: Severity
    status: Literal["resolved", "handed_off"]
    timeline: list[TimelineEntry]
    retrospective: Retrospective
