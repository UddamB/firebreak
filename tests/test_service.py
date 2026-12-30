import asyncio

import pytest

from firebreak.models import Decision
from firebreak.service import BusyError, ConflictError


async def settle(service, incident_id, after=0):
    """The next event that pauses or ends the run."""
    async for event in service.follow(incident_id, after):
        if event and event["type"] in ("approval_required", "postmortem", "failed"):
            return event


def approve(option):
    return Decision(action="approve", option_id=option["id"])


async def test_runs_to_approval_and_then_to_a_postmortem(service_at):
    async with service_at() as service:
        id = await service.open_incident("checkout-latency")
        gate = await settle(service, id)
        await service.decide(id, approve(gate["options"][0]))
        end = await settle(service, id, gate["seq"])
        assert end["postmortem"]["status"] == "resolved"


async def test_an_approval_survives_a_restart(service_at):
    async with service_at() as service:
        id = await service.open_incident("payments-tls")
        gate = await settle(service, id)
    async with service_at() as service:
        assert await service.recover() == []
        await service.decide(id, approve(gate["options"][0]))
        end = await settle(service, id, gate["seq"])
        assert end["postmortem"]["status"] == "resolved"


async def test_a_run_killed_midway_resumes_where_it_stopped(service_at):
    async with service_at(offline_think_time=0.05) as service:
        id = await service.open_incident("payments-tls")
        async for event in service.follow(id):
            if event and event["type"] == "diagnose":
                break
    async with service_at() as service:
        assert await service.recover() == [id]
        gate = await settle(service, id)
        assert gate["type"] == "approval_required"
        kinds = [e["type"] for e in await service.events(id)]
        assert kinds.count("triage") == 1, "finished work must not be repeated"


async def test_rewind_forks_production_along_with_the_conversation(service_at):
    async with service_at() as service:
        id = await service.open_incident("recommendations-oom")
        gate = await settle(service, id)
        fix, restart = gate["options"][:2]

        await service.decide(id, approve(restart))
        assert (await settle(service, id, gate["seq"]))["type"] == "approval_required"

        await service.rewind(id, gate["seq"])
        await service.decide(id, approve(fix))
        end = await settle(service, id, gate["seq"])
        assert end["type"] == "postmortem"
        labels = [t["label"] for t in end["postmortem"]["timeline"]]
        assert not any("Restart" in label for label in labels)

        # And again from the same point, to be sure the fork left it reusable.
        await service.rewind(id, gate["seq"])
        await service.decide(id, Decision(action="take_over"))
        end = await settle(service, id, gate["seq"])
        assert end["postmortem"]["status"] == "handed_off"


async def test_only_offered_options_can_be_approved(service_at):
    async with service_at() as service:
        id = await service.open_incident("checkout-latency")
        with pytest.raises(ConflictError):
            await service.decide(id, Decision(action="take_over"))  # still running
        await settle(service, id)
        with pytest.raises(ConflictError):
            await service.decide(id, approve({"id": "rollback_deploy:dep-imaginary"}))


async def test_a_double_click_applies_one_action(service_at):
    async with service_at() as service:
        id = await service.open_incident("checkout-latency")
        gate = await settle(service, id)
        results = await asyncio.gather(
            *(service.decide(id, approve(gate["options"][0])) for _ in range(5)),
            return_exceptions=True,
        )
        assert sum(r is None for r in results) == 1
        end = await settle(service, id, gate["seq"])
        actions = [t for t in end["postmortem"]["timeline"] if t["kind"] == "action"]
        assert len(actions) == 1


async def test_many_incidents_can_write_at_once(service_at):
    async with service_at(max_active_runs=6) as service:
        ids = [await service.open_incident("search-noisy-neighbour", seed) for seed in range(6)]
        with pytest.raises(BusyError):
            await service.open_incident("search-noisy-neighbour")
        gates = await asyncio.gather(*(settle(service, id) for id in ids))
        assert {g["type"] for g in gates} == {"approval_required"}
