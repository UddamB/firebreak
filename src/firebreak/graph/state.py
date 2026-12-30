"""Graph state.

Parallel investigators write to ``evidence`` and ``reports`` in the same superstep, so those two
channels have reducers. Everything else has a single writer and is simply overwritten.
"""

from __future__ import annotations

import operator
from typing import Annotated, TypedDict

from firebreak.models import (
    Alert,
    AppliedAction,
    Critique,
    Decision,
    Diagnosis,
    Evidence,
    InvestigationTask,
    Postmortem,
    ReviewedOption,
    Specialist,
    SpecialistReport,
    Triage,
    Verification,
)


def merge_evidence(old: dict[str, Evidence], new: dict[str, Evidence]) -> dict[str, Evidence]:
    """Union by ID. IDs are content-derived, so concurrent duplicates collapse safely."""
    return {**old, **new}


class ReportEntry(TypedDict):
    round: int
    specialist: Specialist
    question: str
    report: SpecialistReport


class IncidentInput(TypedDict):
    scenario_id: str
    seed: int


class IncidentState(IncidentInput, total=False):
    alert: Alert
    triage: Triage
    round: int
    tasks: list[InvestigationTask]
    evidence: Annotated[dict[str, Evidence], merge_evidence]
    reports: Annotated[list[ReportEntry], operator.add]
    diagnosis: Diagnosis
    critique: Critique
    guardrail_notes: list[str]
    options: list[ReviewedOption]
    decision: Decision
    actions: Annotated[list[AppliedAction], operator.add]
    verification: Verification
    postmortem: Postmortem


class InvestigatorInput(TypedDict):
    """Payload of each ``Send``: one investigator, one question, no view of its siblings."""

    scenario_id: str
    seed: int
    alert: Alert
    actions: list[AppliedAction]
    round: int
    task: InvestigationTask
