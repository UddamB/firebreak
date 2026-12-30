"""A rule-based chat model, so the whole system runs without an API key.

This is not a transcript player. ``OfflineModel`` is a real ``BaseChatModel``: it receives the same
messages a hosted model would, issues tool calls, reads the results and fills in the same schemas.
Its "reasoning" is a small expert system that scores each observed change on timing, locality and
mechanism. It has no access to scenario IDs or ground truth, only to what the tools return.

It serves three purposes: a free demo, deterministic tests, and a baseline that a hosted model
ought to beat on anything its handful of rules did not anticipate.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolCall, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable, RunnableLambda
from langchain_core.tools import BaseTool
from pydantic import BaseModel

from firebreak.sim.analysis import minute

Json = dict[str, Any]


class OfflineModel(BaseChatModel):
    think_time: float = 0.0

    @property
    def _llm_type(self) -> str:
        return "firebreak-offline"

    def bind_tools(
        self, tools: Sequence[Any], *, tool_choice: str | None = None, **kwargs: Any
    ) -> Runnable[LanguageModelInput, AIMessage]:
        names = [t.name for t in tools if isinstance(t, BaseTool)]
        return self.bind(tool_names=names, **kwargs)

    def with_structured_output(  # type: ignore[override]
        self, schema: type[BaseModel], *, include_raw: bool = False, **kwargs: Any
    ) -> Runnable[LanguageModelInput, BaseModel]:
        response_format = {"type": "json_schema", "json_schema": {"name": schema.__name__}}

        def parse(message: AIMessage) -> BaseModel:
            return schema.model_validate_json(message.text)

        return self.bind(response_format=response_format) | RunnableLambda(parse)

    def _respond(self, messages: list[BaseMessage], kwargs: Json) -> ChatResult:
        context = _read_context(messages)
        tools: list[str] = kwargs.get("tool_names") or []
        if tools:
            calls = _next_tool_calls(tools, context, messages)
            if calls:
                message = AIMessage(
                    content="",
                    tool_calls=[
                        ToolCall(name=n, args=a, id=f"call_{uuid.uuid4().hex[:8]}")
                        for n, a in calls
                    ],
                )
                return ChatResult(generations=[ChatGeneration(message=message)])
        name = kwargs["response_format"]["json_schema"]["name"]
        body = _report(messages) if name == "SpecialistReport" else ANSWERS[name](context)
        message = AIMessage(content=json.dumps(body))
        return ChatResult(generations=[ChatGeneration(message=message)])

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        time.sleep(self.think_time)
        return self._respond(messages, kwargs)

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        await asyncio.sleep(self.think_time)
        return self._respond(messages, kwargs)


def _read_context(messages: list[BaseMessage]) -> Json:
    human = next(m for m in messages if isinstance(m, HumanMessage))
    match = re.search(r"<context>\n(.*)\n</context>", human.text, re.S)
    if not match:
        raise ValueError("no <context> block in prompt")
    parsed: Json = json.loads(match.group(1))
    return parsed


# --------------------------------------------------------------------------------------
# Specialists: which tool to call next
# --------------------------------------------------------------------------------------

type Call = tuple[str, Json]


def _tool_results(messages: list[BaseMessage]) -> list[Json]:
    return [json.loads(m.text) for m in messages if isinstance(m, ToolMessage)]


def _seen(messages: list[BaseMessage]) -> list[Json]:
    return [e for r in _tool_results(messages) for e in r["evidence"]]


def _next_tool_calls(tools: list[str], ctx: Json, messages: list[BaseMessage]) -> list[Call]:
    turn = sum(isinstance(m, AIMessage) for m in messages)
    service: str = ctx["alert"]["service"]
    if "query_metric" in tools:
        return _metrics_calls(turn, service, _tool_results(messages))
    if "cluster_logs" in tools:
        return _logs_calls(turn, service, _tool_results(messages))
    if "inspect_change" in tools:
        return _changes_calls(turn, ctx, _seen(messages))
    if turn == 0:
        alert = ctx["alert"]
        first_round = ctx["round"] == 1
        query = f"{alert['title']} {alert['description']}" if first_round else ctx["question"]
        return [("search_runbooks", {"query": query})]
    return []


def _metrics_calls(turn: int, service: str, results: list[Json]) -> list[Call]:
    if turn == 0:
        return [("describe_service", {"service": service})]
    if turn == 1:
        own: list[Call] = [
            ("query_metric", {"service": service, "metric": m}) for m in results[0]["metrics"]
        ]
        return own + [("describe_service", {"service": d}) for d in results[0]["depends_on"]]
    if turn == 2:
        neighbours = [r for r in results[1:] if r.get("metrics")]
        return [
            ("query_metric", {"service": r["evidence"][0]["service"], "metric": m})
            for r in neighbours
            for m in r["metrics"]
        ][:6]
    return []


def _logs_calls(turn: int, service: str, results: list[Json]) -> list[Call]:
    if turn == 0:
        return [("cluster_logs", {"service": service}), ("describe_service", {"service": service})]
    if turn == 1:
        return [("cluster_logs", {"service": d}) for d in results[1]["depends_on"]]
    return []


LISTERS = {
    "flag": "list_flag_changes",
    "job": "list_jobs",
    "certificate": "list_certificate_events",
    "deploy": "list_deploys",
}


def _changes_calls(turn: int, ctx: Json, seen: list[Json]) -> list[Call]:
    if turn == 0:
        # A first look reaches for deploys, as people do. Follow-ups go where they are pointed.
        question = ctx["question"].lower()
        named = [tool for word, tool in LISTERS.items() if word in question]
        return [(tool, {}) for tool in named or LISTERS.values()]
    if turn == 1:
        recent = [e for e in seen if -60 <= e["change_at_min"] <= 5]
        return [("inspect_change", {"change_id": e["change_id"]}) for e in recent]
    return []


def _report(messages: list[BaseMessage]) -> Json:
    seen = list({e["id"]: e for e in _seen(messages)}.values())
    inspected = {e["change_id"] for e in seen if "Detail:" in e["summary"]}
    notable = [
        e
        for e in seen
        if e["abnormal"]
        or e["kind"] == "runbook"
        or (
            e["kind"] == "change" and ("Detail:" in e["summary"] or e["change_id"] not in inspected)
        )
    ]
    findings = [{"claim": _claim(e), "evidence_ids": [e["id"]]} for e in notable]
    flat = [e["title"] for e in seen if e["kind"] == "metric" and not e["abnormal"]]
    if flat:
        ids = [e["id"] for e in seen if e["kind"] == "metric" and not e["abnormal"]]
        findings.append({"claim": f"No change in {', '.join(flat)}.", "evidence_ids": ids})
    kinds = {e["change_kind"] for e in seen if e["kind"] == "change"}
    gaps = []
    if kinds:
        missing = [k for k in ("deploy", "flag", "job", "certificate") if k not in kinds]
        gaps = [f"Did not look at {k} changes." for k in missing]
    return {"summary": _summarise(notable, seen), "findings": findings, "gaps": gaps}


def _claim(e: Json) -> str:
    if e["kind"] == "change":
        return f"{e['title']} ({minute(e['change_at_min'])})."
    if e["kind"] == "runbook":
        return f"Runbook match: {e['title']}."
    if e["kind"] == "log":
        return f"{e['service']}: “{e['title']}” {e['summary']}"
    return f"{e['title']}: {e['summary']}"


def _summarise(notable: list[Json], seen: list[Json]) -> str:
    if not notable:
        return f"Checked {len(seen)} sources and found nothing out of the ordinary."
    kind = notable[0]["kind"]
    if kind == "metric":
        first = min(notable, key=lambda e: e["onset_min"])
        return f"{len(notable)} metrics left their baseline. {first['title']} moved first, at {minute(first['onset_min'])}."
    if kind == "log":
        return f"The dominant error is “{notable[0]['title']}”, starting {minute(notable[0]['onset_min'])}."
    if kind == "change":
        near = max(notable, key=lambda e: e["change_at_min"])
        n = len({e["change_id"] for e in notable})
        return (
            f"{n} change{'s' if n > 1 else ''} worth a look. Closest to the alert: {near['title']}."
        )
    return f"Closest runbook: {notable[0]['title']}."


# --------------------------------------------------------------------------------------
# Diagnosis rules
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class FailureMode:
    name: str
    symptom: re.Pattern[str]
    cause: re.Pattern[str]
    mechanism: str
    missing_trigger_question: str
    prevention: tuple[str, str]


def _rx(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.I)


FAILURE_MODES = (
    FailureMode(
        "Connection pool exhaustion",
        _rx(r"connection is not available|pool_in_use"),
        _rx(r"poolsize|pool config"),
        "The pool is too small for normal load, so requests queue for a connection until they time out. The database stays idle because the work never reaches it.",
        "Which deploy changed connection pool size or client settings near onset?",
        ("Alert on pool saturation above 85%", "Load-test configuration changes, not only code"),
    ),
    FailureMode(
        "Memory exhaustion",
        _rx(r"outofmemory|oomkilled|memory_pct|heap"),
        _rx(r"in-process|eviction|heap"),
        "State accumulates in the process heap until the container is killed. It restarts empty, then fills again.",
        "Which feature flag was ramped near onset that could keep more state in memory?",
        (
            "Require an eviction policy on in-process caches",
            "Hold flag ramps at 25% until memory is stable for an hour",
        ),
    ),
    FailureMode(
        "Expired certificate",
        _rx(r"x509|certificate has expired|tls handshake"),
        _rx(r"notafter|expired"),
        "The TLS handshake is refused, so calls fail before they reach the callee. That is why the callee looks healthy but receives less traffic.",
        "Which certificate on the call path expired or failed to renew near onset?",
        (
            "Page on certificates within 14 days of expiry",
            "Alert when auto-renewal fails, on the first attempt",
        ),
    ),
    FailureMode(
        "Shared datastore saturation",
        _rx(r"disk_io_util|thread pool queue is full|rejected execution"),
        _rx(r"reindex|bulk|backfill"),
        "Bulk writes saturate the disk, so interactive queries queue behind them. The calling service is a victim.",
        "Which scheduled job started on the shared datastore near onset?",
        ("Throttle bulk jobs by default", "Block bulk jobs on shared stores during peak hours"),
    ),
)


def _triage(ctx: Json) -> Json:
    alert = ctx["alert"]
    ratio = alert["value"] / alert["threshold"]
    paying = alert["service"] in ("payments", "checkout")
    severity = (
        "SEV1" if paying and alert["unit"] == "%" else "SEV2" if paying or ratio > 2.5 else "SEV3"
    )
    service, metric = alert["service"], alert["metric"]
    return {
        "severity": severity,
        "customer_impact": alert["description"].split(". ")[-1],
        "tasks": [
            {
                "specialist": "metrics",
                "question": f"What moved with {service} {metric}, and what stayed flat?",
            },
            {
                "specialist": "logs",
                "question": f"Which errors in {service} and its dependencies began with the incident?",
            },
            {
                "specialist": "changes",
                "question": "Which deploy landed close to the onset, and what did it contain?",
            },
            {
                "specialist": "runbooks",
                "question": f"Which known failure modes look like this {service} alert?",
            },
        ],
    }


def _diagnose(ctx: Json) -> Json:
    evidence: list[Json] = ctx["evidence"]
    onset: float = ctx["onset_min"]
    symptoms = [e for e in evidence if e["abnormal"] and e["kind"] in ("metric", "log")]
    affected = {e["service"] for e in symptoms}
    modes = [
        (mode, hits)
        for mode in FAILURE_MODES
        if (hits := [e for e in symptoms if mode.symptom.search(f"{e['title']} {e['summary']}")])
    ]
    failed = {o["target"] for o in ctx["actions_tried"]}
    relapse = [e["id"] for e in evidence if e["kind"] == "outcome"]

    changes: dict[str, list[Json]] = {}
    for e in evidence:
        if e["kind"] == "change":
            changes.setdefault(e["change_id"], []).append(e)

    hypotheses: list[Json] = []
    explained: set[str] = set()
    for change_id, views in changes.items():
        latest = max(views, key=lambda e: len(e["summary"]))
        text = f"{latest['title']} {latest['summary']}"
        lead = onset - latest["change_at_min"]
        if lead > 60:
            continue
        timing = max(0.0, 0.3 * (1 - lead / 40)) if -1 <= lead <= 20 else 0.05
        locality = 0.12 if latest["service"] in affected else 0.0
        match = next(((m, hits) for m, hits in modes if m.cause.search(text)), None)
        ids = [v["id"] for v in views]
        if match:
            mode, hits = match
            explained.add(mode.name)
            confidence = 0.12 + timing + locality + 0.45
            entry = {
                "title": f"{mode.name}, triggered by {_short_name(latest)}",
                "service": latest["service"],
                "mechanism": mode.mechanism,
                "supporting": ids + [h["id"] for h in hits] + relapse,
                "contradicting": [],
            }
        else:
            confidence = (0.12 + timing + locality) * (0.6 if "Detail:" in text else 1.0)
            unexplained = [h["id"] for _, hits in modes for h in hits][:3]
            entry = {
                "title": f"Regression from {_short_name(latest)}",
                "service": latest["service"],
                "mechanism": f"It landed {lead:.0f} minutes before onset, but nothing in it accounts for the observed errors.",
                "supporting": ids,
                "contradicting": unexplained,
            }
        if change_id in failed:
            confidence *= 0.15
            entry["contradicting"] = [*entry["contradicting"], *relapse]
            entry["supporting"] = [i for i in entry["supporting"] if i not in relapse]
        hypotheses.append(entry | {"change_id": change_id, "confidence": round(confidence, 2)})

    for mode, hits in modes:
        if mode.name not in explained:
            hypotheses.append(
                {
                    "title": f"{mode.name}, trigger not yet found",
                    "service": hits[0]["service"],
                    "change_id": None,
                    "mechanism": mode.mechanism,
                    "confidence": 0.55,
                    "supporting": [h["id"] for h in hits] + relapse,
                    "contradicting": [],
                }
            )
    surge = [
        e for e in symptoms if "requests_per_s" in e["title"] and "+" in e["summary"].split("(")[-1]
    ]
    if surge:
        early = onset - surge[0]["onset_min"]
        flat = [e["id"] for e in evidence if "cpu_pct" in e["title"] and not e["abnormal"]]
        hypotheses.append(
            {
                "title": f"Traffic surge on {surge[0]['service']}",
                "service": surge[0]["service"],
                "change_id": None,
                "mechanism": f"More requests than capacity. But traffic rose {early:.0f} minutes before anything broke, and CPU never moved.",
                "confidence": 0.18,
                "supporting": [surge[0]["id"]],
                "contradicting": flat,
            }
        )
    hypotheses.sort(key=lambda h: h["confidence"], reverse=True)
    return {"hypotheses": hypotheses[:4]}


def _short_name(e: Json) -> str:
    """ "flag reco.cache-v2" rather than the full change title."""
    title: str = e["title"]
    match e["change_kind"]:
        case "deploy":
            return title.split(":")[0]
        case "certificate":
            return next((w for w in title.split() if "." in w), title)
        case kind:
            return f"{kind} {title.split()[0]}"


def _mode_of(hypothesis: Json) -> FailureMode | None:
    return next((m for m in FAILURE_MODES if hypothesis["title"].startswith(m.name)), None)


def _critique(ctx: Json) -> Json:
    hypotheses = ctx["hypotheses"]
    if not hypotheses:
        question = "What changed near onset: any deploy, flag, job or certificate?"
        return {
            "verdict": "needs_evidence",
            "reasoning": "There is no hypothesis to test yet.",
            "follow_ups": [{"specialist": "changes", "question": question}],
        }
    top, rest = hypotheses[0], hypotheses[1:]
    mode = _mode_of(top)
    rival = next((h for h in rest if h["change_id"]), rest[0] if rest else None)
    if top["change_id"] is None and mode is not None:
        reasoning = f"“{mode.name}” names a failure mode, not a cause."
        if rival and rival["change_id"]:
            suspect = rival["title"].removeprefix("Regression from ")
            reasoning += f" {suspect} has the right timing, but nothing in it explains the errors."
        lister = next(t for w, t in LISTERS.items() if w in mode.missing_trigger_question.lower())
        if lister not in ctx["tools_used"]:
            errors = [
                e["title"]
                for e in ctx["evidence"]
                if e["id"] in top["supporting"] and e["kind"] == "log"
            ]
            return {
                "verdict": "needs_evidence",
                "reasoning": reasoning,
                "follow_ups": [
                    {"specialist": "changes", "question": mode.missing_trigger_question},
                    {"specialist": "runbooks", "question": " ".join(errors[:2]) or mode.name},
                ],
            }
        return {
            "verdict": "accept",
            "reasoning": f"{reasoning} No source is left to check.",
            "follow_ups": [],
        }
    reasoning = "The trigger precedes onset, and its content explains the exact errors in the logs."
    if rival:
        reasoning += f" The runner-up, {rival['title'][0].lower()}{rival['title'][1:]}, does not account for them."
    return {"verdict": "accept", "reasoning": reasoning, "follow_ups": []}


ACTION_BY_CHANGE = {
    "deploy": "rollback_deploy",
    "flag": "disable_flag",
    "job": "pause_job",
    "certificate": "rotate_certificate",
}


def _remediate(ctx: Json) -> Json:
    kinds = {e["change_id"]: e["change_kind"] for e in ctx["evidence"] if e["kind"] == "change"}
    tried = {(a["kind"], a["target"]) for a in ctx["actions_tried"]}
    service = ctx["alert"]["service"]
    options: list[Json] = []

    def offer(kind: str, target: str, rationale: str, effect: str) -> None:
        if (kind, target) not in tried:
            options.append(
                {"kind": kind, "target": target, "rationale": rationale, "expected_effect": effect}
            )

    ranked = [h for h in ctx["hypotheses"] if h["change_id"] in kinds]
    if ranked:
        top = ranked[0]
        offer(
            ACTION_BY_CHANGE[kinds[top["change_id"]]],
            top["change_id"],
            "Removes the trigger itself.",
            f"{ctx['alert']['metric']} back under threshold within 15 minutes.",
        )
    offer(
        "restart_service",
        service,
        "Clears the symptoms fast. The cause stays in place.",
        "Brief relief at best. Expect a relapse.",
    )
    if len(ranked) > 1 and ranked[1]["confidence"] >= 0.2:
        rival = ranked[1]
        offer(
            ACTION_BY_CHANGE[kinds[rival["change_id"]]],
            rival["change_id"],
            "Rules out the runner-up. The evidence argues against it.",
            "Probably no change.",
        )
    offer(
        "scale_out",
        service,
        "Adds capacity while the cause is being fixed.",
        "Partial relief if the bottleneck is per instance.",
    )
    return {"options": options[:3]}


def _retrospective(ctx: Json) -> Json:
    top = ctx["hypotheses"][0] if ctx["hypotheses"] else None
    mode = _mode_of(top) if top else None
    alert, resolved = ctx["alert"], ctx["status"] == "resolved"
    failed = [a for a in ctx["actions_tried"] if a["status"] != "resolved"]
    cause = top["title"] if top else "Not established"
    ending = (
        f"It recovered after the action “{ctx['actions_tried'][-1]['label']}”."
        if resolved
        else "The incident was handed to the on-call engineer before it was resolved."
    )
    factors = [
        e["title"]
        for e in ctx["evidence"]
        if e["kind"] == "change" and top and e["change_id"] == top["change_id"]
    ][:1]
    if failed:
        factors.append(
            f"“{failed[0]['label']}” was tried first and did not hold, which extended the outage."
        )
    factors.append("Detection relied on the customer-facing symptom. Nothing alerted on the cause.")
    items = [
        {"title": t, "priority": p}
        for t, p in zip(mode.prevention if mode else (), ("P0", "P1"), strict=False)
    ]
    items.append(
        {
            "title": "Add this failure to the runbook, including the misleading signals",
            "priority": "P2",
        }
    )
    return {
        "title": f"{alert['service']}: {cause[0].lower()}{cause[1:]}",
        "summary": f"{alert['title'][0].upper()}{alert['title'][1:]}. {ending}",
        "root_cause": f"{cause}. {top['mechanism']}" if top else cause,
        "contributing_factors": factors,
        "action_items": items,
    }


ANSWERS: dict[str, Callable[[Json], Json]] = {
    "Triage": _triage,
    "Diagnosis": _diagnose,
    "Critique": _critique,
    "RemediationPlan": _remediate,
    "Retrospective": _retrospective,
}
