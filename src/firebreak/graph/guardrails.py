"""Checks that run in code between the model and anything that matters.

Prompts ask for good behaviour. These functions do not ask.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from firebreak.models import (
    ActionKind,
    AppliedAction,
    Diagnosis,
    Evidence,
    Hypothesis,
    RemediationPlan,
    ReviewedOption,
    RiskAssessment,
    SpecialistReport,
    Verification,
)
from firebreak.sim import World

# Confidence a hypothesis may claim without a named trigger, and without any evidence at all.
MAX_CONFIDENCE_WITHOUT_TRIGGER = 0.6
MAX_CONFIDENCE_WITHOUT_EVIDENCE = 0.1
TRIGGER_AFTER_ONSET_TOLERANCE_MIN = 2


def check_report(
    report: SpecialistReport, evidence: Mapping[str, Evidence]
) -> tuple[SpecialistReport, list[str]]:
    """Drop citations of evidence the specialist never saw, and findings left with none."""
    notes: list[str] = []
    kept = []
    for f in report.findings:
        valid = [i for i in f.evidence_ids if i in evidence]
        if len(valid) < len(f.evidence_ids):
            notes.append(f"Removed an unknown citation from: {f.claim}")
        if valid:
            kept.append(f.model_copy(update={"evidence_ids": valid}))
        else:
            notes.append(f"Dropped an uncited finding: {f.claim}")
    return report.model_copy(update={"findings": kept}), notes


def check_diagnosis(
    diagnosis: Diagnosis,
    evidence: Mapping[str, Evidence],
    onset_min: float | None,
) -> tuple[Diagnosis, list[str]]:
    """Validate citations and causality, cap unearned confidence, and re-rank."""
    changes = {e.change.id: e.change for e in evidence.values() if e.change}
    notes: list[str] = []
    checked: list[Hypothesis] = []
    for h in diagnosis.hypotheses:
        supporting = [i for i in h.supporting if i in evidence]
        contradicting = [i for i in h.contradicting if i in evidence]
        unknown = len(h.supporting) + len(h.contradicting) - len(supporting) - len(contradicting)
        if unknown:
            notes.append(f"Removed {unknown} unknown citation(s) from “{h.title}”.")

        confidence = min(1.0, max(0.0, h.confidence))
        change_id = h.change_id
        if change_id is not None and change_id not in changes:
            notes.append(f"“{h.title}” names a change nobody has observed ({change_id}).")
            change_id = None
        if change_id is not None and onset_min is not None:
            late_by = changes[change_id].at_min - onset_min
            if late_by > TRIGGER_AFTER_ONSET_TOLERANCE_MIN:
                notes.append(f"“{h.title}” blames a change made {late_by:.0f} min after onset.")
                confidence = min(confidence, MAX_CONFIDENCE_WITHOUT_EVIDENCE)
        if change_id is None and confidence > MAX_CONFIDENCE_WITHOUT_TRIGGER:
            notes.append(f"Capped confidence in “{h.title}”: no trigger identified.")
            confidence = MAX_CONFIDENCE_WITHOUT_TRIGGER
        if not supporting:
            confidence = min(confidence, MAX_CONFIDENCE_WITHOUT_EVIDENCE)
        checked.append(
            h.model_copy(
                update={
                    "supporting": supporting,
                    "contradicting": contradicting,
                    "confidence": round(confidence, 2),
                    "change_id": change_id,
                }
            )
        )
    checked.sort(key=lambda h: h.confidence, reverse=True)
    return Diagnosis(hypotheses=checked), notes


BASE_RISK: dict[ActionKind, tuple[int, bool, str]] = {
    ActionKind.DISABLE_FLAG: (0, True, "Takes effect in seconds and can be re-enabled"),
    ActionKind.PAUSE_JOB: (0, True, "Job resumes from its checkpoint"),
    ActionKind.SCALE_OUT: (0, True, "Adds capacity without touching running instances"),
    ActionKind.RESTART_SERVICE: (1, True, "Drops in-flight requests during the rolling restart"),
    ActionKind.ROLLBACK_DEPLOY: (1, True, "Ships an older build; schema must be compatible"),
    ActionKind.ROTATE_CERTIFICATE: (1, False, "The old certificate cannot be restored"),
}

VERB = {
    ActionKind.DISABLE_FLAG: "Disable flag",
    ActionKind.PAUSE_JOB: "Pause job",
    ActionKind.SCALE_OUT: "Scale out",
    ActionKind.RESTART_SERVICE: "Restart",
    ActionKind.ROLLBACK_DEPLOY: "Roll back",
    ActionKind.ROTATE_CERTIFICATE: "Rotate certificate",
}


def label_action(kind: ActionKind, target: str, world: World) -> str:
    if target in world.scenario.services:
        return f"{VERB[kind]} {target}"
    title = world.change(target).title
    short = {
        ActionKind.ROLLBACK_DEPLOY: title.split(":")[0],
        ActionKind.DISABLE_FLAG: title.split(" ")[0],
        ActionKind.PAUSE_JOB: title.split(" ")[0],
        ActionKind.ROTATE_CERTIFICATE: next((w for w in title.split() if "." in w), target),
    }
    return f"{VERB[kind]} {short.get(kind, target)}"


def assess_risk(kind: ActionKind, target: str, world: World) -> RiskAssessment:
    """Risk is computed from the action and the topology. The model gets no say in it."""
    score, reversible, reason = BASE_RISK[kind]
    reasons = [reason]
    service = target if target in world.scenario.services else world.change(target).service
    dependents = world.dependents(service)
    if dependents and kind not in (ActionKind.DISABLE_FLAG, ActionKind.PAUSE_JOB):
        reasons.append(f"{service} serves {', '.join(dependents)}")
    if not reversible:
        score += 1
    tier = ("low", "medium", "high")[min(score, 2)]
    return RiskAssessment(tier=tier, reversible=reversible, reasons=reasons)


def review_plan(
    plan: RemediationPlan, world: World, tried: Sequence[AppliedAction], limit: int = 3
) -> tuple[list[ReviewedOption], list[str]]:
    """Allow only actions that exist, target something real and have not already failed."""
    done = {(a.kind, a.target) for a in tried}
    notes: list[str] = []
    out: list[ReviewedOption] = []
    for o in plan.options:
        key = (o.kind, o.target)
        if o.target not in world.valid_targets(o.kind):
            notes.append(f"Rejected {o.kind.value} on “{o.target}”: not a valid target.")
        elif key in done:
            notes.append(f"Rejected {label_action(*key, world)}: already tried.")
        elif any((r.option.kind, r.option.target) == key for r in out):
            continue
        else:
            out.append(
                ReviewedOption(
                    id=f"{o.kind.value}:{o.target}",
                    option=o,
                    label=label_action(*key, world),
                    risk=assess_risk(*key, world),
                )
            )
    return out[:limit], notes


def verify_recovery(world: World) -> Verification:
    """Judge the last action from the SLI alone. No model is asked whether it worked."""
    sli = world.sli()
    threshold = world.scenario.alert.threshold
    since = [v for t, v in sli.points if t > world.actions[-1].at_min]
    settled = since[-5:]
    value = sum(settled) / len(settled)
    unit = sli.unit if sli.unit == "%" else f" {sli.unit}"
    reading = f"{value:,.1f}{unit}" if value < 100 else f"{value:,.0f}{unit}"
    limit = f"{threshold:,.0f}{unit}"
    if value < threshold:
        status, text = "resolved", f"Held under the {limit} threshold for 5 minutes, now {reading}."
    elif min(since) < threshold:
        status, text = "relapsed", f"Dipped under {limit}, then climbed back to {reading}."
    else:
        status, text = "unresolved", f"Never got under {limit}. Now {reading}."
    return Verification(status=status, summary=text, value=round(value, 2), threshold=threshold)
