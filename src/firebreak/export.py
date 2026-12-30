"""Builds the static demo: the web UI plus recordings of real runs.

An incident is a tree, because it branches at every approval. The exporter walks that tree with the
same rewind the product uses, so visitors to the static page can take any branch without a server.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
from pathlib import Path
from typing import Any

from firebreak.api import WEB, scenario_list
from firebreak.events import Event
from firebreak.models import Decision
from firebreak.service import TERMINAL, WAITING, IncidentService, open_service
from firebreak.settings import Settings
from firebreak.sim import SCENARIOS

type Tree = dict[str, Any]


async def _settle(service: IncidentService, incident_id: str, after: int) -> list[Event]:
    """Collect events until the run pauses or ends."""
    out: list[Event] = []
    async for event in service.follow(incident_id, after):
        if event is None:
            continue
        out.append(event)
        if event["type"] == WAITING:
            break
    if out[-1]["type"] == "failed":
        raise RuntimeError(out[-1]["message"])
    return out


def _clean(events: list[Event]) -> list[Event]:
    start = events[0]["at"]
    return [
        {k: v for k, v in e.items() if k not in ("seq", "at", "checkpoint_id")}
        | {"ms": round((e["at"] - start) * 1000)}
        for e in events
    ]


async def _walk(service: IncidentService, incident_id: str, after: int) -> Tree:
    events = await _settle(service, incident_id, after)
    last = events[-1]
    tree: Tree = {"events": _clean(events), "branches": {}}
    if last["type"] in TERMINAL:
        return tree
    choices = [Decision(action="approve", option_id=o["id"]) for o in last["options"]]
    for decision in [*choices, Decision(action="take_over")]:
        await service.rewind(incident_id, last["seq"])
        await service.decide(incident_id, decision)
        key = decision.option_id or decision.action
        tree["branches"][key] = await _walk(service, incident_id, last["seq"])
    return tree


async def _record(service: IncidentService, scenario_id: str) -> Tree:
    return await _walk(service, await service.open_incident(scenario_id), 0)


def prepare_site(out: Path) -> Path:
    if out.exists():
        if not (out / "recordings").is_dir():
            raise SystemExit(f"{out} exists and is not a previous export; refusing to replace it")
        shutil.rmtree(out)
    shutil.copytree(WEB, out)
    index = out / "index.html"
    marked = index.read_text(encoding="utf-8").replace("<html ", "<html data-recorded ", 1)
    index.write_text(marked, encoding="utf-8")
    recordings = out / "recordings"
    recordings.mkdir()
    return recordings


async def export_demo(recordings: Path, settings: Settings) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        settings = settings.model_copy(update={"data_dir": Path(tmp)})
        async with open_service(settings) as service:
            trees = await asyncio.gather(*(_record(service, s) for s in SCENARIOS))
    for scenario_id, tree in zip(SCENARIOS, trees, strict=True):
        body = json.dumps(tree, separators=(",", ":"))
        (recordings / f"{scenario_id}.json").write_text(body, encoding="utf-8")
    meta = {"model": settings.model, "recorded": True, "scenarios": scenario_list()}
    (recordings / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
