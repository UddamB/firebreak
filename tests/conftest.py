from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from firebreak.graph import build_graph, checkpoint_serde
from firebreak.llm import OfflineModel
from firebreak.service import IncidentService, open_service
from firebreak.settings import Settings

type OpenService = Callable[..., AbstractAsyncContextManager[IncidentService]]


class Incident:
    """Drives one incident through the graph without the service around it."""

    def __init__(self, scenario_id: str, model: Any = None, **settings: Any) -> None:
        self.graph = build_graph(
            model or OfflineModel(),
            Settings(_env_file=None, **settings),
            InMemorySaver(serde=checkpoint_serde()),
        )
        self.scenario_id = scenario_id
        self.config: RunnableConfig = {"configurable": {"thread_id": "test"}}

    async def start(self) -> dict[str, Any]:
        return await self.graph.ainvoke({"scenario_id": self.scenario_id, "seed": 0}, self.config)

    async def decide(
        self, action: str, option_id: str | None = None, note: str = ""
    ) -> dict[str, Any]:
        answer = {"action": action, "option_id": option_id, "note": note}
        return await self.graph.ainvoke(Command(resume=answer), self.config)

    async def waiting(self) -> bool:
        return bool((await self.graph.aget_state(self.config)).interrupts)


@pytest.fixture
def incident() -> type[Incident]:
    return Incident


@pytest.fixture
def service_at(tmp_path: Path) -> OpenService:
    """Open a service on the same data directory as often as a test needs."""

    @asynccontextmanager
    async def opener(**overrides: Any) -> AsyncIterator[IncidentService]:
        settings = Settings(
            _env_file=None, data_dir=tmp_path, **{"offline_think_time": 0, **overrides}
        )
        async with open_service(settings) as service:
            yield service

    return opener
