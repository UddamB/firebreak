"""HTTP API and static UI."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from firebreak.models import Decision
from firebreak.service import (
    BusyError,
    ConflictError,
    IncidentService,
    NotFoundError,
    open_service,
)
from firebreak.settings import Settings, get_settings
from firebreak.sim import SCENARIOS, World

WEB = Path(__file__).parent / "web"


class OpenIncident(BaseModel):
    scenario_id: str
    seed: int = 0


class Rewind(BaseModel):
    seq: int


def scenario_list() -> list[dict[str, object]]:
    return [
        {
            "id": s.id,
            "title": s.title,
            "blurb": s.blurb,
            "sli": World(s).sli().model_dump(mode="json"),
        }
        for s in SCENARIOS.values()
    ]


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with open_service(settings) as service:
            app.state.service = service
            await service.recover()
            yield

    app = FastAPI(title="Firebreak", lifespan=lifespan)

    def service(request: Request) -> IncidentService:
        found: IncidentService = request.app.state.service
        return found

    for error, status in ((NotFoundError, 404), (ConflictError, 409), (BusyError, 429)):

        async def handler(_: Request, exc: Exception, status: int = status) -> JSONResponse:
            return JSONResponse({"detail": str(exc)}, status)

        app.add_exception_handler(error, handler)

    @app.get("/api/meta")
    async def meta() -> dict[str, object]:
        return {"model": settings.model, "scenarios": scenario_list()}

    @app.post("/api/incidents", status_code=201)
    async def open_incident(body: OpenIncident, request: Request) -> dict[str, str]:
        if body.scenario_id not in SCENARIOS:
            raise HTTPException(404, "unknown scenario")
        return {"id": await service(request).open_incident(body.scenario_id, body.seed)}

    @app.post("/api/incidents/{incident_id}/decision", status_code=202)
    async def decide(incident_id: str, body: Decision, request: Request) -> None:
        await service(request).decide(incident_id, body)

    @app.post("/api/incidents/{incident_id}/rewind", status_code=202)
    async def rewind(incident_id: str, body: Rewind, request: Request) -> None:
        await service(request).rewind(incident_id, body.seq)

    @app.post("/api/incidents/{incident_id}/retry", status_code=202)
    async def retry(incident_id: str, request: Request) -> None:
        await service(request).retry(incident_id)

    @app.get("/api/incidents/{incident_id}/events")
    async def events(
        incident_id: str, request: Request, last_event_id: Annotated[int, Header()] = 0
    ) -> StreamingResponse:
        svc = service(request)
        await svc.events(incident_id)  # 404 before the stream starts

        async def stream() -> AsyncIterator[str]:
            async for event in svc.follow(incident_id, last_event_id):
                if event is None:
                    yield ": keep-alive\n\n"
                else:
                    yield f"id: {event['seq']}\ndata: {json.dumps(event)}\n\n"

        return StreamingResponse(
            stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
        )

    app.mount("/", StaticFiles(directory=WEB, html=True), name="web")
    return app
