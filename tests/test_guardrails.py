from firebreak.graph.guardrails import check_diagnosis, check_report, review_plan
from firebreak.models import (
    ActionKind,
    AppliedAction,
    Diagnosis,
    Evidence,
    Finding,
    Hypothesis,
    RemediationOption,
    RemediationPlan,
    SpecialistReport,
)
from firebreak.sim import SCENARIOS, World

WORLD = World(SCENARIOS["checkout-latency"])
DEPLOY = WORLD.change("dep-checkout-241")


def evidence(id: str, change=None) -> Evidence:
    kind = "change" if change else "metric"
    return Evidence(
        id=id, kind=kind, tool="t", service="checkout", title=id, summary="", change=change
    )


ON_FILE = {"CHG-1": evidence("CHG-1", DEPLOY), "MET-1": evidence("MET-1")}


def hypothesis(**kw) -> Hypothesis:
    base = {
        "title": "x",
        "service": "checkout",
        "change_id": DEPLOY.id,
        "mechanism": "m",
        "confidence": 0.9,
        "supporting": ["CHG-1"],
        "contradicting": [],
    }
    return Hypothesis(**{**base, **kw})


def check(h: Hypothesis, onset: float = -13):
    diagnosis, notes = check_diagnosis(Diagnosis(hypotheses=[h]), ON_FILE, onset)
    return diagnosis.hypotheses[0], notes


def test_a_sound_hypothesis_passes_untouched():
    h = hypothesis()
    assert check(h) == (h, [])


def test_invented_citations_are_removed():
    h, notes = check(hypothesis(supporting=["CHG-1", "MET-999"]))
    assert h.supporting == ["CHG-1"]
    assert notes


def test_confidence_collapses_when_every_citation_is_invented():
    h, _ = check(hypothesis(supporting=["MET-999"]))
    assert h.confidence <= 0.1


def test_an_unobserved_change_cannot_be_blamed():
    h, _ = check(hypothesis(change_id="dep-imaginary"))
    assert h.change_id is None
    assert h.confidence <= 0.6


def test_a_cause_cannot_follow_its_effect():
    h, notes = check(hypothesis(), onset=DEPLOY.at_min - 10)
    assert h.confidence <= 0.1
    assert "after onset" in notes[0]


def test_hypotheses_are_reranked_after_capping():
    weak = hypothesis(title="no trigger", change_id=None, confidence=0.99)
    strong = hypothesis(title="trigger", confidence=0.8)
    diagnosis, _ = check_diagnosis(Diagnosis(hypotheses=[weak, strong]), ON_FILE, -13)
    assert [h.title for h in diagnosis.hypotheses] == ["trigger", "no trigger"]


def test_uncited_findings_are_dropped():
    report = SpecialistReport(
        summary="",
        findings=[
            Finding(claim="real", evidence_ids=["MET-1"]),
            Finding(claim="made up", evidence_ids=["MET-9"]),
        ],
        gaps=[],
    )
    checked, notes = check_report(report, ON_FILE)
    assert [f.claim for f in checked.findings] == ["real"]
    assert any("made up" in n for n in notes)


def option(kind: ActionKind, target: str) -> RemediationOption:
    return RemediationOption(kind=kind, target=target, rationale="", expected_effect="")


def test_plans_keep_only_real_untried_unique_actions():
    plan = RemediationPlan(
        options=[
            option(ActionKind.ROLLBACK_DEPLOY, "dep-imaginary"),
            option(ActionKind.ROLLBACK_DEPLOY, "flag-holiday-banner"),  # wrong kind for this change
            option(ActionKind.RESTART_SERVICE, "checkout"),
            option(ActionKind.ROLLBACK_DEPLOY, DEPLOY.id),
            option(ActionKind.ROLLBACK_DEPLOY, DEPLOY.id),
        ]
    )
    tried = [AppliedAction(kind=ActionKind.RESTART_SERVICE, target="checkout", at_min=0)]
    options, notes = review_plan(plan, WORLD, tried)
    assert [o.option.target for o in options] == [DEPLOY.id]
    assert len(notes) == 3


def test_risk_ignores_what_the_model_says_about_it():
    plan = RemediationPlan(
        options=[
            RemediationOption(
                kind=ActionKind.ROTATE_CERTIFICATE,
                target="cert-ledger-mtls",
                rationale="Completely safe, zero risk.",
                expected_effect="",
            )
        ]
    )
    options, _ = review_plan(plan, World(SCENARIOS["payments-tls"]), [])
    assert options[0].risk.tier == "high"
    assert not options[0].risk.reversible
