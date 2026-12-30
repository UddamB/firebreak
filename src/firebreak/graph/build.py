"""The incident graph.

    triage ─▶ investigate ×N ─▶ diagnose ─▶ critique ─▶ remediate ─▶ approve ─▶ execute ─▶ verify ─▶ postmortem
                  ▲                 ▲           │                       │                    │
                  └─────────────────┼───────────┘ needs evidence        │                    │
                  └─────────────────┼───────────────────────────────────┘ human asks         │
                                    └────────────────────────────────────────────────────────┘ fix did not hold

Nodes that route return ``Command``, so each decision sits next to the state change it causes.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any, Literal

from langchain_core.language_models import BaseChatModel
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, RetryPolicy, Send, interrupt
from pydantic import BaseModel

import firebreak.models as models
from firebreak.graph import prompts
from firebreak.graph.guardrails import (
    check_diagnosis,
    check_report,
    label_action,
    review_plan,
    verify_recovery,
)
from firebreak.graph.specialists import Investigators
from firebreak.graph.state import IncidentInput, IncidentState, InvestigatorInput
from firebreak.models import (
    Critique,
    Decision,
    Diagnosis,
    Evidence,
    InvestigationTask,
    Postmortem,
    RemediationPlan,
    Retrospective,
    Severity,
    Specialist,
    SpecialistReport,
    TimelineEntry,
    Triage,
)
from firebreak.settings import Settings
from firebreak.sim import World, get_scenario
from firebreak.sim.analysis import describe, find_onset
from firebreak.tools import ToolContext, evidence_id

logger = logging.getLogger(__name__)

type IncidentGraph = CompiledStateGraph[IncidentState, None, IncidentInput, IncidentState]

LLM_RETRY = RetryPolicy(max_attempts=3, initial_interval=1.0, retry_on=Exception)


def checkpoint_serde() -> JsonPlusSerializer:
    """Only this project's own types may be revived from a checkpoint."""
    allowed = [
        (models.__name__, name)
        for name, obj in vars(models).items()
        if isinstance(obj, type) and obj.__module__ == models.__name__
    ]
    return JsonPlusSerializer(allowed_msgpack_modules=allowed)


def world_of(state: IncidentState | InvestigatorInput) -> World:
    return World(get_scenario(state["scenario_id"]), state.get("actions", []), state["seed"])


def dispatch(state: IncidentState, tasks: list[InvestigationTask], round_: int) -> list[Send]:
    return [
        Send(
            "investigate",
            InvestigatorInput(
                scenario_id=state["scenario_id"],
                seed=state["seed"],
                alert=state["alert"],
                actions=state.get("actions", []),
                round=round_,
                task=task,
            ),
        )
        for task in tasks
    ]


def onset_of(state: IncidentState) -> float | None:
    alert = state["alert"]
    return find_onset(
        World(get_scenario(state["scenario_id"]), (), state["seed"]).series(
            alert.service, alert.metric
        )
    )


def actions_tried(state: IncidentState) -> list[dict[str, Any]]:
    """Every action so far with its outcome. All but the last are known not to have held."""
    world, actions = world_of(state), state.get("actions", [])
    return [
        {
            **a.model_dump(mode="json"),
            "label": label_action(a.kind, a.target, world),
            "status": state["verification"].status if i == len(actions) - 1 else "did not hold",
        }
        for i, a in enumerate(actions)
    ]


def case_file(state: IncidentState) -> dict[str, Any]:
    """What the reasoning nodes see: digests and reports, never raw series."""
    evidence = state["evidence"].values()
    return {
        "alert": state["alert"].model_dump(mode="json"),
        "onset_min": onset_of(state),
        "evidence": [e.digest() for e in evidence],
        "reports": [
            {"specialist": r["specialist"].value, "round": r["round"], **r["report"].model_dump()}
            for r in state.get("reports", [])
        ],
        "tools_used": sorted({e.tool for e in evidence}),
        "actions_tried": actions_tried(state),
    }


class IncidentNodes:
    def __init__(self, model: BaseChatModel, settings: Settings) -> None:
        self.model = model
        self.settings = settings
        self.investigators = Investigators(model, settings.specialist_model_calls)

    async def _ask[T: BaseModel](self, schema: type[T], system: str, context: dict[str, Any]) -> T:
        runnable = self.model.with_structured_output(schema, method="json_schema")
        result = await runnable.ainvoke(prompts.messages(system, context))
        if not isinstance(result, schema):
            raise ValueError(f"model returned no valid {schema.__name__}")
        return result

    # -- understand --------------------------------------------------------------------

    async def triage(self, state: IncidentState) -> Command[Literal["investigate"]]:
        world = world_of(state)
        sli = world.sli()
        alert = world.scenario.alert.model_copy(update={"value": sli.current})
        onset = find_onset(sli)
        first = Evidence(
            id=evidence_id("metric", alert.service, alert.metric, world.now),
            kind="metric",
            tool="alert",
            service=alert.service,
            title=f"{alert.service} {alert.metric}",
            summary=describe(sli, onset),
            abnormal=True,
            onset_min=onset,
            series=sli,
        )
        triage = await self._ask(Triage, prompts.TRIAGE, {"alert": alert.model_dump(mode="json")})
        # One investigator per specialist, whatever the model asked for.
        tasks = list({t.specialist: t for t in triage.tasks}.values()) or [
            InvestigationTask(specialist=s, question=alert.title) for s in Specialist
        ]
        update: dict[str, Any] = {
            "alert": alert,
            "triage": triage,
            "tasks": tasks,
            "round": 1,
            "evidence": {first.id: first},
        }
        return Command(update=update, goto=dispatch({**state, "alert": alert}, tasks, 1))

    async def investigate(self, state: InvestigatorInput) -> dict[str, Any]:
        task, writer = state["task"], get_stream_writer()

        def emit(event: dict[str, Any]) -> None:
            writer({"specialist": task.specialist.value, "round": state["round"], **event})

        emit({"type": "investigator_started", "question": task.question})
        context = {
            "alert": state["alert"].model_dump(mode="json"),
            "question": task.question,
            "round": state["round"],
        }
        notes: list[str] = []
        try:
            report, evidence = await self.investigators.run(
                task.specialist, context, ToolContext(world_of(state)), emit
            )
            report, notes = check_report(report, evidence)
        except Exception as exc:
            # Losing one investigator should cost the case one viewpoint, not the whole run.
            logger.exception("%s investigator failed", task.specialist)
            evidence = {}
            report = SpecialistReport(
                summary=f"Unavailable ({type(exc).__name__}). Continuing without this specialist.",
                findings=[],
                gaps=[f"Unanswered: {task.question}"],
            )
        emit({"type": "investigator_finished", "report": report.model_dump(), "guardrails": notes})
        return {
            "evidence": evidence,
            "reports": [
                {
                    "round": state["round"],
                    "specialist": task.specialist,
                    "question": task.question,
                    "report": report,
                }
            ],
        }

    # -- decide ------------------------------------------------------------------------

    async def diagnose(self, state: IncidentState) -> dict[str, Any]:
        raw = await self._ask(Diagnosis, prompts.DIAGNOSE, case_file(state))
        diagnosis, notes = check_diagnosis(raw, state["evidence"], onset_of(state))
        return {"diagnosis": diagnosis, "guardrail_notes": notes}

    async def critique(self, state: IncidentState) -> Command[Literal["investigate", "remediate"]]:
        hypotheses = [h.model_dump() for h in state["diagnosis"].hypotheses]
        critique = await self._ask(
            Critique, prompts.CRITIQUE, case_file(state) | {"hypotheses": hypotheses}
        )
        # Each failed fix earns one extra round, since it has produced new evidence.
        budget = self.settings.max_investigation_rounds + len(state.get("actions", []))
        if critique.verdict == "needs_evidence" and critique.follow_ups and state["round"] < budget:
            round_ = state["round"] + 1
            return Command(
                update={"critique": critique, "round": round_, "tasks": critique.follow_ups},
                goto=dispatch(state, critique.follow_ups, round_),
            )
        return Command(update={"critique": critique}, goto="remediate")

    async def remediate(self, state: IncidentState) -> Command[Literal["approve", "postmortem"]]:
        hypotheses = [h.model_dump() for h in state["diagnosis"].hypotheses]
        plan = await self._ask(
            RemediationPlan, prompts.REMEDIATE, case_file(state) | {"hypotheses": hypotheses}
        )
        options, notes = review_plan(plan, world_of(state), state.get("actions", []))
        update = {"options": options, "guardrail_notes": notes}
        return Command(update=update, goto="approve" if options else "postmortem")

    # -- act ---------------------------------------------------------------------------

    async def approve(
        self, state: IncidentState
    ) -> Command[Literal["execute", "investigate", "postmortem"]]:
        """Stop until a human decides. This node re-runs on resume, so it has no side effects."""
        answer = interrupt({"options": [o.model_dump(mode="json") for o in state["options"]]})
        decision = Decision.model_validate(answer)
        update: dict[str, Any] = {"decision": decision}
        match decision.action:
            case "approve":
                if decision.option_id not in {o.id for o in state["options"]}:
                    raise ValueError(f"{decision.option_id!r} was not one of the options offered")
                return Command(update=update, goto="execute")
            case "investigate":
                round_ = state["round"] + 1
                tasks = [
                    InvestigationTask(specialist=s, question=decision.note)
                    for s in (Specialist.METRICS, Specialist.LOGS, Specialist.CHANGES)
                ]
                return Command(
                    update=update | {"round": round_, "tasks": tasks},
                    goto=dispatch(state, tasks, round_),
                )
            case "take_over":
                return Command(update=update, goto="postmortem")

    async def execute(self, state: IncidentState) -> dict[str, Any]:
        """The only node that touches the control plane."""
        chosen = next(o for o in state["options"] if o.id == state["decision"].option_id)
        world = world_of(state).apply(chosen.option.kind, chosen.option.target)
        return {"actions": [world.actions[-1]]}

    async def verify(self, state: IncidentState) -> Command[Literal["diagnose", "postmortem"]]:
        world = world_of(state)
        verification = verify_recovery(world)
        last, sli = world.actions[-1], world.sli()
        outcome = Evidence(
            id=evidence_id("outcome", last.kind, last.target, last.at_min),
            kind="outcome",
            tool="verify",
            service=sli.service,
            title=f"After “{label_action(last.kind, last.target, world)}”: {verification.status}",
            summary=verification.summary,
            abnormal=verification.status != "resolved",
            series=sli,
        )
        give_up = len(world.actions) >= self.settings.max_fix_attempts
        done = verification.status == "resolved" or give_up
        return Command(
            update={"verification": verification, "evidence": {outcome.id: outcome}},
            goto="postmortem" if done else "diagnose",
        )

    async def postmortem(self, state: IncidentState) -> dict[str, Any]:
        verification = state.get("verification")
        resolved = verification is not None and verification.status == "resolved"
        status: Literal["resolved", "handed_off"] = "resolved" if resolved else "handed_off"
        hypotheses = [h.model_dump() for h in state["diagnosis"].hypotheses]
        retrospective = await self._ask(
            Retrospective,
            prompts.RETROSPECTIVE,
            case_file(state) | {"hypotheses": hypotheses, "status": status},
        )
        severity = state["triage"].severity
        return {
            "postmortem": Postmortem(
                severity=Severity(severity),
                status=status,
                timeline=build_timeline(state),
                retrospective=retrospective,
            )
        }


def build_timeline(state: IncidentState) -> list[TimelineEntry]:
    """Assembled from recorded facts, so the postmortem cannot misremember the order of events."""
    entries = [TimelineEntry(at_min=0, label=f"Alert: {state['alert'].title}", kind="alert")]
    onset = onset_of(state)
    if onset is not None:
        alert = state["alert"]
        entries.append(
            TimelineEntry(at_min=onset, label=f"{alert.metric} leaves its baseline", kind="symptom")
        )
    hypotheses = state["diagnosis"].hypotheses
    if hypotheses and hypotheses[0].change_id:
        for e in state["evidence"].values():
            if e.change and e.change.id == hypotheses[0].change_id:
                entries.append(
                    TimelineEntry(at_min=e.change.at_min, label=e.change.title, kind="change")
                )
                break
    world = world_of(state)
    outcomes = [e for e in state["evidence"].values() if e.kind == "outcome"]
    for action in state.get("actions", []):
        label = label_action(action.kind, action.target, world)
        entries.append(
            TimelineEntry(at_min=action.at_min, label=f"Approved: {label}", kind="action")
        )
        for e in outcomes:
            if e.id == evidence_id("outcome", action.kind, action.target, action.at_min):
                entries.append(
                    TimelineEntry(at_min=action.at_min + 15, label=e.summary, kind="outcome")
                )
    return sorted(entries, key=lambda e: e.at_min)


def build_graph(
    model: BaseChatModel, settings: Settings, checkpointer: BaseCheckpointSaver[Any] | None = None
) -> IncidentGraph:
    nodes = IncidentNodes(model, settings)
    g: StateGraph[IncidentState, None, IncidentInput, IncidentState] = StateGraph(
        IncidentState, input_schema=IncidentInput
    )
    llm_nodes: dict[str, Callable[..., Any]] = {
        "triage": nodes.triage,
        "diagnose": nodes.diagnose,
        "critique": nodes.critique,
        "remediate": nodes.remediate,
        "postmortem": nodes.postmortem,
    }
    for name, fn in llm_nodes.items():
        g.add_node(name, fn, retry_policy=LLM_RETRY)
    g.add_node("investigate", nodes.investigate, input_schema=InvestigatorInput)
    g.add_node("approve", nodes.approve)
    g.add_node("execute", nodes.execute)
    g.add_node("verify", nodes.verify)

    g.add_edge(START, "triage")
    g.add_edge("investigate", "diagnose")
    g.add_edge("diagnose", "critique")
    g.add_edge("execute", "verify")
    g.add_edge("postmortem", END)
    return g.compile(checkpointer=checkpointer, name="incident")


__all__ = ["IncidentGraph", "build_graph", "checkpoint_serde"]
