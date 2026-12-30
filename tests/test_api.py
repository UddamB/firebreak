import json

import pytest
from fastapi.testclient import TestClient

from firebreak.api import create_app
from firebreak.settings import Settings


@pytest.fixture
def client(tmp_path):
    settings = Settings(_env_file=None, data_dir=tmp_path, offline_think_time=0)
    with TestClient(create_app(settings)) as c:
        yield c


def read_until(client, url, stop, headers=None):
    events = []
    with client.stream("GET", url, headers=headers or {}) as response:
        for line in response.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
                if events[-1]["type"] in stop:
                    break
    return events


def test_full_incident_over_http(client):
    id = client.post("/api/incidents", json={"scenario_id": "checkout-latency"}).json()["id"]
    url = f"/api/incidents/{id}"

    # TestClient buffers open-ended streams, so take over to end the run before reading.
    for _ in range(200):
        if client.post(f"{url}/decision", json={"action": "take_over"}).status_code == 202:
            break
    else:
        pytest.fail("never reached the approval gate")

    events = read_until(client, f"{url}/events", {"postmortem", "failed"})
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    assert events[-1]["postmortem"]["status"] == "handed_off"

    resumed = read_until(
        client, f"{url}/events", {"postmortem"}, {"Last-Event-ID": str(len(events) - 2)}
    )
    assert [e["seq"] for e in resumed] == [len(events) - 1, len(events)]


def test_errors(client):
    assert client.post("/api/incidents", json={"scenario_id": "nope"}).status_code == 404
    assert client.get("/api/incidents/nope/events").status_code == 404
    assert (
        client.post("/api/incidents/nope/decision", json={"action": "take_over"}).status_code == 404
    )


def test_meta_and_ui(client):
    meta = client.get("/api/meta").json()
    assert len(meta["scenarios"]) == 4
    assert "truth" not in json.dumps(meta)
    assert "Firebreak" in client.get("/").text
