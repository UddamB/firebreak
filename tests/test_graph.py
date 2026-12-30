import re
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from langchain.agents.middleware import ModelRetryMiddleware

from firebreak.graph import specialists
from firebreak.llm import OfflineModel, offline
from firebreak.models import Specialist
from firebreak.sim import SCENARIOS
from firebreak.tools import TOOLS


@pytest.mark.parametrize("scenario_id", SCENARIOS)
async def test_finds_the_cause_and_stops_for_approval(incident, scenario_id):
    run = incident(scenario_id)
    state = await run.start()
    truth = SCENARIOS[scenario_id].truth
    assert state["diagnosis"].hypotheses[0].change_id == truth.change_id
    assert await run.waiting()
    assert not state.get("actions")

    option = state["options"][0]
    assert (option.option.kind, option.option.target) == truth.fix
    state = await run.decide("approve", option.id)
    assert state["verification"].status == "resolved"
    assert state["postmortem"].status == "resolved"


async def test_every_citation_resolves_to_evidence_on_file(incident):
    state = await incident("search-noisy-neighbour").start()
    cited = {i for h in state["diagnosis"].hypotheses for i in h.supporting + h.contradicting}
    cited |= {i for r in state["reports"] for f in r["report"].findings for i in f.evidence_ids}
    assert cited
    assert cited <= state["evidence"].keys()


async def test_the_critic_sends_investigators_back(incident):
    state = await incident("recommendations-oom").start()
    assert state["round"] == 2
    second = [r for r in state["reports"] if r["round"] == 2]
    assert {r["specialist"] for r in second} == {Specialist.CHANGES, Specialist.RUNBOOKS}


async def test_the_round_budget_bounds_the_critic(incident):
    state = await incident("recommendations-oom", max_investigation_rounds=1).start()
    assert state["round"] == 1
    assert state["critique"].verdict == "needs_evidence"
    assert state["diagnosis"].hypotheses[0].change_id is None


async def test_a_relapse_becomes_evidence_and_reopens_the_diagnosis(incident):
    run = incident("recommendations-oom")
    await run.start()
    state = await run.decide("approve", "restart_service:recommendations")
    assert state["verification"].status == "relapsed"
    assert await run.waiting()
    outcomes = [e.id for e in state["evidence"].values() if e.kind == "outcome"]
    assert outcomes[0] in state["diagnosis"].hypotheses[0].supporting
    assert "restart_service:recommendations" not in [o.id for o in state["options"]]


async def test_hands_off_after_the_last_attempt(incident):
    run = incident("payments-tls", max_fix_attempts=1)
    await run.start()
    state = await run.decide("approve", "restart_service:payments")
    assert state["postmortem"].status == "handed_off"
    assert not await run.waiting()


async def test_taking_over_changes_nothing_in_production(incident):
    run = incident("payments-tls")
    await run.start()
    state = await run.decide("take_over")
    assert not state.get("actions")
    assert state["postmortem"].status == "handed_off"


async def test_a_human_question_starts_another_round(incident):
    run = incident("checkout-latency")
    before = await run.start()
    state = await run.decide("investigate", note="Were any jobs running?")
    assert state["round"] == before["round"] + 1
    assert await run.waiting()


class LogsAreDown(OfflineModel):
    async def _agenerate(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
        if "cluster_logs" in kwargs.get("tool_names", []):
            raise ConnectionError("log store unreachable")
        return await super()._agenerate(messages, *args, **kwargs)


async def test_losing_one_investigator_does_not_lose_the_incident(incident, monkeypatch):
    without_backoff = partial(ModelRetryMiddleware, initial_delay=0)
    monkeypatch.setattr(specialists, "ModelRetryMiddleware", without_backoff)
    run = incident("checkout-latency", LogsAreDown())
    state = await run.start()
    logs = next(r for r in state["reports"] if r["specialist"] == Specialist.LOGS)
    assert "Unavailable" in logs["report"].summary
    assert state["diagnosis"].hypotheses[0].change_id == "dep-checkout-241"
    assert await run.waiting()


def test_investigators_hold_no_tool_that_can_write():
    names = {t.name for tools in TOOLS.values() for t in tools}
    assert all(re.match(r"(describe|query|cluster|list|inspect|search)_", n) for n in names)


def test_the_offline_model_cannot_see_the_answers():
    source = Path(offline.__file__).read_text()
    assert "scenarios" not in source
    assert "GroundTruth" not in source
    ids = {c.id for s in SCENARIOS.values() for c in s.changes} | SCENARIOS.keys()
    assert not [i for i in ids if i in source]
