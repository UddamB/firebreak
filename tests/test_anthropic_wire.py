"""Runs whole incidents through ChatAnthropic against a local stand-in for the Messages API.

The stand-in answers with the offline model, so this checks the plumbing rather than the quality:
that requests avoid parameters current models reject, and that tool calls and structured output
survive the round trip.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from firebreak.llm import OfflineModel, get_model
from firebreak.settings import Settings


def text_of(content) -> str:
    return content if isinstance(content, str) else "".join(b.get("text", "") for b in content)


def to_langchain(body):
    out = [SystemMessage(text_of(body["system"]))]
    for m in body["messages"]:
        blocks = (
            m["content"]
            if isinstance(m["content"], list)
            else [{"type": "text", "text": m["content"]}]
        )
        results = [b for b in blocks if b["type"] == "tool_result"]
        if results:
            out += [
                ToolMessage(text_of(b["content"]), tool_call_id=b["tool_use_id"]) for b in results
            ]
        elif m["role"] == "user":
            out.append(HumanMessage(text_of(blocks)))
        else:
            calls = [
                {"name": b["name"], "args": b["input"], "id": b["id"]}
                for b in blocks
                if b["type"] == "tool_use"
            ]
            out.append(AIMessage("", tool_calls=calls))
    return out


@pytest.fixture
def anthropic_api(monkeypatch):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(body)
            schema = body["output_config"]["format"]["schema"]["title"]
            reply = (
                OfflineModel()
                ._respond(
                    to_langchain(body),
                    {
                        "tool_names": [t["name"] for t in body.get("tools", [])],
                        "response_format": {"json_schema": {"name": schema}},
                    },
                )
                .generations[0]
                .message
            )
            content = [
                {"type": "tool_use", "id": c["id"], "name": c["name"], "input": c["args"]}
                for c in reply.tool_calls
            ] or [{"type": "text", "text": reply.text}]
            payload = json.dumps(
                {
                    "id": "msg_1",
                    "type": "message",
                    "role": "assistant",
                    "model": body["model"],
                    "content": content,
                    "stop_sequence": None,
                    "stop_reason": "tool_use" if reply.tool_calls else "end_turn",
                    "usage": {"input_tokens": 100, "output_tokens": 10},
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    yield requests
    server.shutdown()


async def test_a_full_incident_over_the_anthropic_api(anthropic_api, incident):
    model = get_model(Settings(_env_file=None, model="anthropic:claude-opus-5-6"))
    run = incident("recommendations-oom", model)
    state = await run.start()
    assert state["diagnosis"].hypotheses[0].change_id == "flag-reco-cache-v2"
    state = await run.decide("approve", state["options"][0].id)
    assert state["postmortem"].status == "resolved"

    for body in anthropic_api:
        assert body["model"] == "claude-opus-5-6"
        assert body["max_tokens"] == 16_000
        # Current models reject forced tool use and sampling parameters.
        assert body.get("tool_choice", {"type": "auto"})["type"] == "auto"
        assert not {"temperature", "top_p", "top_k"} & body.keys()
        assert body["output_config"]["format"]["type"] == "json_schema"
