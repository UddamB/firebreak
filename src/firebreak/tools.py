"""Read-only investigation tools.

Every tool returns ``(content, artifact)``. The model reads ``content``, a compact JSON digest.
The graph keeps ``artifact``, the full ``Evidence`` objects, taken straight from the tool message.
Evidence therefore enters the case file without passing through a model.

Nothing in this module can change production. The control plane is only reachable from the
``execute`` node, after the approval gate.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from langchain.tools import ToolRuntime
from langchain_core.tools import BaseTool, tool

from firebreak.knowledge import get_runbooks
from firebreak.models import Change, ChangeKind, Evidence, Specialist
from firebreak.sim import World
from firebreak.sim.analysis import describe, find_onset, minute


@dataclass(frozen=True)
class ToolContext:
    """Injected by the runtime. Models never see it and cannot set it."""

    world: World


type ToolOutput = tuple[str, list[Evidence]]

ID_PREFIX = {
    "metric": "MET",
    "log": "LOG",
    "change": "CHG",
    "topology": "TOP",
    "runbook": "RUN",
    "outcome": "OUT",
}


def evidence_id(kind: str, *parts: object) -> str:
    """Stable ID: the same observation always gets the same ID, so repeats deduplicate."""
    return f"{ID_PREFIX[kind]}-{hashlib.sha256(repr(parts).encode()).hexdigest()[:5]}"


def _output(evidence: list[Evidence], note: str = "") -> ToolOutput:
    body: dict[str, object] = {"evidence": [e.digest() for e in evidence]}
    if note:
        body["note"] = note
    return json.dumps(body), evidence


# -- metrics -----------------------------------------------------------------------------


@tool(response_format="content_and_artifact")
def describe_service(service: str, runtime: ToolRuntime[ToolContext]) -> ToolOutput:
    """List a service's metrics, what it depends on, and what depends on it."""
    world = runtime.context.world
    metrics, deps = world.list_metrics(service), world.dependencies(service)
    summary = (
        f"Metrics: {', '.join(metrics) or 'none'}. Depends on: {', '.join(deps) or 'nothing'}. "
        f"Used by: {', '.join(world.dependents(service)) or 'nothing'}."
    )
    ev = Evidence(
        id=evidence_id("topology", service),
        kind="topology",
        tool="describe_service",
        service=service,
        title=f"{service}: topology",
        summary=summary,
    )
    content, artifact = _output([ev])
    body = json.loads(content) | {"metrics": metrics, "depends_on": list(deps)}
    return json.dumps(body), artifact


@tool(response_format="content_and_artifact")
def query_metric(service: str, metric: str, runtime: ToolRuntime[ToolContext]) -> ToolOutput:
    """Read one metric. Returns its baseline, current value and when it left the baseline."""
    world = runtime.context.world
    try:
        series = world.series(service, metric)
    except KeyError as exc:
        return _output([], f"{exc.args[0]}. Available: {world.list_metrics(service)}")
    onset = find_onset(series)
    ev = Evidence(
        id=evidence_id("metric", service, metric, world.now),
        kind="metric",
        tool="query_metric",
        service=service,
        title=f"{service} {metric}",
        summary=describe(series, onset),
        abnormal=onset is not None,
        onset_min=onset,
        series=series,
    )
    return _output([ev])


# -- logs --------------------------------------------------------------------------------


@tool(response_format="content_and_artifact")
def cluster_logs(service: str, runtime: ToolRuntime[ToolContext]) -> ToolOutput:
    """Group a service's logs from the last 30 minutes by message template, errors first."""
    world = runtime.context.world
    out = [
        Evidence(
            id=evidence_id("log", service, c.message, world.now),
            kind="log",
            tool="cluster_logs",
            service=service,
            title=c.message,
            summary=f"{c.level} ×{c.count:,} in 30 min, first seen {minute(c.first_seen)}.",
            abnormal=c.level != "INFO",
            onset_min=float(c.first_seen) if c.level != "INFO" else None,
        )
        for c in world.logs(service)
    ]
    return _output(out, "" if out else f"No logs for {service} in this window.")


# -- changes -----------------------------------------------------------------------------


def _change_evidence(change: Change, tool_name: str, inspected: bool = False) -> Evidence:
    text = f"{change.kind.value.capitalize()} by {change.author} at {minute(change.at_min)}."
    # The detail stays hidden until inspect_change is called, for people and models alike.
    visible = change if inspected else change.model_copy(update={"detail": ""})
    return Evidence(
        id=evidence_id("change", change.id, inspected),
        kind="change",
        tool=tool_name,
        service=change.service,
        title=change.title,
        summary=f"{text} Detail: {change.detail}" if inspected else text,
        change=visible,
    )


def _list_changes(
    runtime: ToolRuntime[ToolContext], kind: ChangeKind, tool_name: str
) -> ToolOutput:
    found = runtime.context.world.changes(kind)
    return _output(
        [_change_evidence(c, tool_name) for c in found],
        "" if found else f"No {kind.value} changes in the last four hours.",
    )


@tool(response_format="content_and_artifact")
def list_deploys(runtime: ToolRuntime[ToolContext]) -> ToolOutput:
    """List recent deploys across all services."""
    return _list_changes(runtime, ChangeKind.DEPLOY, "list_deploys")


@tool(response_format="content_and_artifact")
def list_flag_changes(runtime: ToolRuntime[ToolContext]) -> ToolOutput:
    """List recent feature-flag changes. Flags change behaviour without a deploy."""
    return _list_changes(runtime, ChangeKind.FLAG, "list_flag_changes")


@tool(response_format="content_and_artifact")
def list_jobs(runtime: ToolRuntime[ToolContext]) -> ToolOutput:
    """List scheduled and batch jobs that ran recently."""
    return _list_changes(runtime, ChangeKind.JOB, "list_jobs")


@tool(response_format="content_and_artifact")
def list_certificate_events(runtime: ToolRuntime[ToolContext]) -> ToolOutput:
    """List certificate expiries and failed renewals."""
    return _list_changes(runtime, ChangeKind.CERTIFICATE, "list_certificate_events")


@tool(response_format="content_and_artifact")
def inspect_change(change_id: str, runtime: ToolRuntime[ToolContext]) -> ToolOutput:
    """Read the diff or configuration behind one change."""
    try:
        change = runtime.context.world.change(change_id)
    except KeyError as exc:
        return _output([], str(exc.args[0]))
    return _output([_change_evidence(change, "inspect_change", inspected=True)])


# -- runbooks ----------------------------------------------------------------------------


@tool(response_format="content_and_artifact")
async def search_runbooks(query: str, runtime: ToolRuntime[ToolContext]) -> ToolOutput:
    """Search the runbooks. Use exact symptoms and error strings."""
    docs = await get_runbooks().ainvoke(query)
    return _output(
        [
            Evidence(
                id=evidence_id("runbook", d.metadata["slug"]),
                kind="runbook",
                tool="search_runbooks",
                service="runbooks",
                title=d.metadata["title"],
                summary=d.page_content.split("\n", 1)[1].strip(),
            )
            for d in docs
        ],
        "" if docs else "No runbook matched.",
    )


TOOLS: dict[Specialist, list[BaseTool]] = {
    Specialist.METRICS: [describe_service, query_metric],
    Specialist.LOGS: [describe_service, cluster_logs],
    Specialist.CHANGES: [
        list_deploys,
        list_flag_changes,
        list_jobs,
        list_certificate_events,
        inspect_change,
    ],
    Specialist.RUNBOOKS: [search_runbooks],
}
