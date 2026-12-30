"""Scores the graph against the scenarios' ground truth.

Each case plays a full incident with a reviewer who always approves the first recommendation, so
the score covers the diagnosis and its consequences. Varying the seed varies the telemetry noise.
"""

from __future__ import annotations

import asyncio
import statistics
import time
from collections import Counter
from collections.abc import Sequence
from typing import Any

from langchain_core.callbacks import UsageMetadataCallbackHandler
from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from pydantic import BaseModel

from firebreak.graph import build_graph, checkpoint_serde
from firebreak.settings import Settings
from firebreak.sim import SCENARIOS, get_scenario


class CaseResult(BaseModel):
    scenario_id: str
    seed: int
    error: str | None = None
    cause_correct: bool = False
    fooled_by_red_herring: bool = False
    first_fix_correct: bool = False
    resolved: bool = False
    rounds: int = 0
    actions: int = 0
    tool_calls: int = 0
    tokens: int = 0
    seconds: float = 0


async def run_case(
    model: BaseChatModel, settings: Settings, scenario_id: str, seed: int
) -> CaseResult:
    truth = get_scenario(scenario_id).truth
    graph = build_graph(model, settings, InMemorySaver(serde=checkpoint_serde()))
    usage = UsageMetadataCallbackHandler()
    config: RunnableConfig = {
        "configurable": {"thread_id": f"{scenario_id}-{seed}"},
        "callbacks": [usage],
        "run_name": f"eval-{scenario_id}-{seed}",
    }
    result = CaseResult(scenario_id=scenario_id, seed=seed)
    counts: Counter[str] = Counter()
    payload: Any = {"scenario_id": scenario_id, "seed": seed}
    started, first = time.perf_counter(), True
    try:
        while True:
            async for event in graph.astream(payload, config, stream_mode="custom"):
                counts[event["type"]] += 1
            snapshot = await graph.aget_state(config)
            state = snapshot.values
            if first:
                hypotheses = state["diagnosis"].hypotheses
                top = hypotheses[0].change_id if hypotheses else None
                result.cause_correct = top == truth.change_id
                result.fooled_by_red_herring = top in truth.red_herrings
                option = state["options"][0].option if state["options"] else None
                result.first_fix_correct = (
                    option is not None and (option.kind, option.target) == truth.fix
                )
                first = False
            if not snapshot.interrupts:
                break
            payload = Command(resume={"action": "approve", "option_id": state["options"][0].id})
        result.resolved = state["postmortem"].status == "resolved"
        result.rounds = state["round"]
        result.actions = len(state.get("actions", []))
    except Exception as exc:
        result.error = f"{type(exc).__name__}: {exc}"
    result.tool_calls = counts["tool_call"]
    result.tokens = sum(u["total_tokens"] for u in usage.usage_metadata.values())
    result.seconds = round(time.perf_counter() - started, 2)
    return result


async def run_suite(
    model: BaseChatModel, settings: Settings, seeds: int = 5, concurrency: int = 4
) -> list[CaseResult]:
    gate = asyncio.Semaphore(concurrency)

    async def one(scenario_id: str, seed: int) -> CaseResult:
        async with gate:
            return await run_case(model, settings, scenario_id, seed)

    return list(await asyncio.gather(*(one(s, seed) for s in SCENARIOS for seed in range(seeds))))


def to_markdown(results: Sequence[CaseResult]) -> str:
    def share(rows: Sequence[CaseResult], field: str) -> str:
        return f"{sum(getattr(r, field) for r in rows)}/{len(rows)}"

    def mean(rows: Sequence[CaseResult], field: str) -> str:
        return f"{statistics.mean(getattr(r, field) for r in rows):.1f}"

    lines = [
        "| Scenario | Root cause | Fooled by red herring | Right first fix | Resolved | Rounds | Tool calls | Tokens |",
        "|---|---|---|---|---|---|---|---|",
    ]
    groups = [(s, [r for r in results if r.scenario_id == s]) for s in SCENARIOS]
    for name, rows in [*groups, ("**All**", list(results))]:
        if rows:
            cells = [
                share(rows, f)
                for f in ("cause_correct", "fooled_by_red_herring", "first_fix_correct", "resolved")
            ]
            cells += [mean(rows, f) for f in ("rounds", "tool_calls", "tokens")]
            lines.append(f"| {name} | {' | '.join(cells)} |")
    errors = [r for r in results if r.error]
    lines += [f"\n{r.scenario_id} seed {r.seed} failed: {r.error}" for r in errors]
    return "\n".join(lines)
