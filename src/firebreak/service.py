"""Runs incidents in the background and turns graph activity into events.

Requests never wait on the graph. A run is an asyncio task that appends to the event log, and
clients follow the log. Closing the browser therefore does not stop an investigation.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from langchain_core.callbacks import UsageMetadataCallbackHandler
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command

from firebreak.events import Event, EventStore
from firebreak.graph.build import IncidentGraph, build_graph, checkpoint_serde
from firebreak.llm import get_model
from firebreak.models import Decision
from firebreak.settings import Settings
from firebreak.sim import World, get_scenario

logger = logging.getLogger(__name__)

WAITING = "approval_required"
TERMINAL = frozenset({"postmortem", "failed"})


class NotFoundError(LookupError):
    pass


class ConflictError(RuntimeError):
    """The incident is not in a state that allows the request."""


class BusyError(RuntimeError):
    pass


class IncidentService:
    def __init__(self, graph: IncidentGraph, store: EventStore, max_active_runs: int = 8) -> None:
        self._graph = graph
        self._store = store
        self._max_active = max_active_runs
        self._runs: dict[str, asyncio.Task[None]] = {}
        self._changed: defaultdict[str, asyncio.Condition] = defaultdict(asyncio.Condition)

    # -- lifecycle ---------------------------------------------------------------------

    async def recover(self) -> list[str]:
        """Resume incidents that were mid-run when the process stopped."""
        resumed = []
        for incident_id in await self._store.incidents():
            events = await self._store.read(incident_id)
            if events and events[-1]["type"] not in {WAITING, *TERMINAL}:
                thread: RunnableConfig = {"configurable": {"thread_id": incident_id}}
                started = bool((await self._graph.aget_state(thread)).values)
                opened = events[0]
                first = {"scenario_id": opened["scenario_id"], "seed": opened["seed"]}
                self._launch(incident_id, None if started else first)
                resumed.append(incident_id)
        return resumed

    async def close(self) -> None:
        for task in self._runs.values():
            task.cancel()
        await asyncio.gather(*self._runs.values(), return_exceptions=True)

    # -- commands ----------------------------------------------------------------------

    async def open_incident(self, scenario_id: str, seed: int = 0) -> str:
        scenario = get_scenario(scenario_id)
        self._check_capacity()
        incident_id = uuid.uuid4().hex[:12]
        await self._store.create(incident_id, scenario_id, seed)
        sli = World(scenario, seed=seed).sli()
        alert = scenario.alert.model_copy(update={"value": sli.current})
        await self._emit(
            incident_id,
            {
                "type": "opened",
                "scenario_id": scenario_id,
                "seed": seed,
                "alert": alert.model_dump(mode="json"),
                "sli": sli.model_dump(mode="json"),
            },
        )
        self._launch(incident_id, {"scenario_id": scenario_id, "seed": seed})
        return incident_id

    async def decide(self, incident_id: str, decision: Decision) -> None:
        pending = (await self._events(incident_id))[-1]
        if pending["type"] != WAITING or incident_id in self._runs:
            raise ConflictError("this incident is not waiting for a decision")
        if decision.action == "approve" and decision.option_id not in {
            o["id"] for o in pending["options"]
        }:
            raise ConflictError(f"{decision.option_id!r} was not one of the options offered")
        if decision.action == "investigate" and not decision.note.strip():
            raise ConflictError("a further investigation needs a question")
        self._check_capacity()
        self._launch(
            incident_id,
            Command(resume=decision.model_dump()),
            checkpoint_id=pending["checkpoint_id"],
            announce={"type": "decision", "decision": decision.model_dump()},
        )

    async def retry(self, incident_id: str) -> None:
        """Continue a failed run from its last good checkpoint."""
        events = await self._events(incident_id)
        if events[-1]["type"] != "failed" or incident_id in self._runs:
            raise ConflictError("this incident has not failed")
        self._check_capacity()
        await self._store.truncate(incident_id, events[-1]["seq"] - 1)
        self._launch(incident_id, None)

    async def rewind(self, incident_id: str, seq: int) -> None:
        """Return to an earlier decision. Production is part of the state, so it rewinds too."""
        events = await self._events(incident_id)
        if incident_id in self._runs:
            raise ConflictError("this incident is still running")
        point = next((e for e in events if e["seq"] == seq and e["type"] == WAITING), None)
        if point is None:
            raise ConflictError("only a decision point can be rewound to")
        # A checkpoint keeps the answer its interrupt was given, so resuming the original would
        # replay the old decision. A copy has the same state and no answer.
        fork = await self._graph.aupdate_state(
            {
                "configurable": {
                    "thread_id": incident_id,
                    "checkpoint_ns": "",
                    "checkpoint_id": point["checkpoint_id"],
                }
            },
            None,
            as_node="__copy__",
        )
        await self._store.truncate(incident_id, seq - 1)
        event = {k: v for k, v in point.items() if k not in ("seq", "at")}
        event["checkpoint_id"] = fork["configurable"]["checkpoint_id"]
        await self._emit(incident_id, event)

    # -- queries -----------------------------------------------------------------------

    async def follow(self, incident_id: str, after: int = 0) -> AsyncIterator[Event | None]:
        """Yield events after ``after`` and then new ones as they land. ``None`` is a heartbeat."""
        await self._events(incident_id)
        condition = self._changed[incident_id]
        while True:
            async with condition:
                batch = await self._store.read(incident_id, after)
                if not batch:
                    try:
                        await asyncio.wait_for(condition.wait(), timeout=15)
                    except TimeoutError:
                        yield None
                    continue
            for event in batch:
                after = event["seq"]
                yield event
            if batch[-1]["type"] in TERMINAL:
                return

    async def events(self, incident_id: str) -> list[Event]:
        return await self._events(incident_id)

    # -- internals ---------------------------------------------------------------------

    async def _events(self, incident_id: str) -> list[Event]:
        events = await self._store.read(incident_id)
        if not events:
            raise NotFoundError(incident_id)
        return events

    def _check_capacity(self) -> None:
        if len(self._runs) >= self._max_active:
            raise BusyError("too many incidents are running, try again shortly")

    async def _notify(self, incident_id: str) -> None:
        condition = self._changed[incident_id]
        async with condition:
            condition.notify_all()

    async def _emit(self, incident_id: str, event: Event) -> None:
        await self._store.append(incident_id, event)
        await self._notify(incident_id)

    def _launch(
        self,
        incident_id: str,
        payload: Any,
        checkpoint_id: str | None = None,
        announce: Event | None = None,
    ) -> None:
        task = asyncio.create_task(self._run(incident_id, payload, checkpoint_id, announce))
        self._runs[incident_id] = task

    async def _run(
        self, incident_id: str, payload: Any, checkpoint_id: str | None, announce: Event | None
    ) -> None:
        usage = UsageMetadataCallbackHandler()
        thread: RunnableConfig = {"configurable": {"thread_id": incident_id}}
        config: RunnableConfig = {
            "configurable": {"thread_id": incident_id}
            | ({"checkpoint_id": checkpoint_id} if checkpoint_id else {}),
            "callbacks": [usage],
            "run_name": f"incident-{incident_id}",
        }
        last: Event
        try:
            if announce:
                await self._emit(incident_id, announce)
            parts: AsyncIterator[Any] = self._graph.astream(
                payload, config, stream_mode=["tasks", "custom"]
            )
            async for mode, data in parts:
                for event in [data] if mode == "custom" else describe_task(data):
                    await self._emit(incident_id, event)
            snapshot = await self._graph.aget_state(thread)
            if usage.usage_metadata:
                totals = [
                    {"model": m, "input": u["input_tokens"], "output": u["output_tokens"]}
                    for m, u in usage.usage_metadata.items()
                ]
                await self._emit(incident_id, {"type": "usage", "models": totals})
            if snapshot.interrupts:
                last = {
                    "type": WAITING,
                    "checkpoint_id": snapshot.config["configurable"]["checkpoint_id"],
                    **snapshot.interrupts[0].value,
                }
            else:
                # Emitted last because clients stop listening when they see it.
                last = {
                    "type": "postmortem",
                    "postmortem": snapshot.values["postmortem"].model_dump(mode="json"),
                }
        except Exception as exc:
            logger.exception("incident %s failed", incident_id)
            last = {"type": "failed", "message": f"{type(exc).__name__}: {exc}"}
        # Released before the final event, so whoever reacts to that event can act at once.
        self._runs.pop(incident_id, None)
        await self._emit(incident_id, last)


@asynccontextmanager
async def open_service(settings: Settings) -> AsyncIterator[IncidentService]:
    """Wire up a service from settings.

    Checkpoints and events live in separate files on purpose. SQLite allows one writer per file,
    and parallel investigators keep both busy at the same moment.
    """
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    checkpoints = str(settings.data_dir / "checkpoints.db")
    async with AsyncSqliteSaver.from_conn_string(checkpoints) as saver:
        saver.serde = checkpoint_serde()
        store = await EventStore.open(str(settings.data_dir / "events.db"))
        graph = build_graph(get_model(settings), settings, saver)
        service = IncidentService(graph, store, settings.max_active_runs)
        try:
            yield service
        finally:
            await service.close()
            await store.close()


def _dump(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, list):
        return [_dump(v) for v in value]
    return value


def describe_task(task: dict[str, Any]) -> list[Event]:
    """Translate one LangGraph task record into UI events."""
    node = task["name"]
    if "input" in task:
        return [{"type": "node_started", "node": node}]
    if task.get("interrupts"):
        return []
    out: list[Event] = []
    result = task["result"]
    keys = {
        "triage": ("triage", "round"),
        "diagnose": ("diagnosis", "guardrail_notes"),
        "critique": ("critique", "round"),
        "remediate": ("options", "guardrail_notes"),
        "execute": ("actions",),
        "verify": ("verification",),
    }.get(node)
    if keys and result:
        out.append({"type": node, **{k: _dump(result[k]) for k in keys if k in result}})
        if node == "verify":
            outcome = next(iter(result["evidence"].values()))
            out[-1] |= {"evidence": _dump(outcome), "sli": _dump(outcome.series)}
    return [*out, {"type": "node_finished", "node": node}]
