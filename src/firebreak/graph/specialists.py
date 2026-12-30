"""Investigator agents: one ``create_agent`` loop per specialist, each with its own tools."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from langchain.agents import create_agent
from langchain.agents.middleware import (
    AgentMiddleware,
    ModelCallLimitMiddleware,
    ModelRetryMiddleware,
)
from langchain.agents.structured_output import ProviderStrategy
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from firebreak.graph.prompts import SPECIALISTS, render
from firebreak.models import Evidence, Specialist, SpecialistReport
from firebreak.tools import TOOLS, ToolContext

type Emit = Callable[[dict[str, Any]], None]


class Investigators:
    def __init__(self, model: BaseChatModel, max_model_calls: int) -> None:
        middleware: list[AgentMiddleware[Any, ToolContext, Any]] = [
            ModelRetryMiddleware(max_retries=2, on_failure="error"),
            ModelCallLimitMiddleware(run_limit=max_model_calls, exit_behavior="end"),
        ]
        self._agents = {
            s: create_agent(
                model,
                TOOLS[s],
                system_prompt=SPECIALISTS[s],
                context_schema=ToolContext,
                # Native JSON-schema output. The alternative forces a tool call, which some
                # models reject and which ends the loop early on others.
                response_format=ProviderStrategy(SpecialistReport),
                middleware=middleware,
                name=f"{s.value}_investigator",
            )
            for s in Specialist
        }

    async def run(
        self, specialist: Specialist, context: dict[str, Any], tools: ToolContext, emit: Emit
    ) -> tuple[SpecialistReport, dict[str, Evidence]]:
        """Run one investigation, emitting tool activity as it happens."""
        evidence: dict[str, Evidence] = {}
        report: SpecialistReport | None = None
        stream = self._agents[specialist].astream(
            {"messages": [HumanMessage(render(context))]}, context=tools, stream_mode="updates"
        )
        async for update in stream:
            for values in update.values():
                if not isinstance(values, dict):
                    continue
                report = values.get("structured_response", report)
                for message in values.get("messages", []):
                    if isinstance(message, AIMessage):
                        for call in message.tool_calls:
                            emit({"type": "tool_call", "tool": call["name"], "args": call["args"]})
                    elif isinstance(message, ToolMessage):
                        new = [e for e in message.artifact or [] if e.id not in evidence]
                        evidence.update({e.id: e for e in new})
                        if new:
                            emit(
                                {
                                    "type": "evidence",
                                    "items": [e.model_dump(mode="json") for e in new],
                                }
                            )
        if report is None:
            report = SpecialistReport(
                summary="Ran out of budget before reaching a conclusion.",
                findings=[],
                gaps=["The investigation was cut short; its raw evidence is still on file."],
            )
        return report, evidence
