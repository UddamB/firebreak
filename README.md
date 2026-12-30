# Firebreak

**A multi-agent incident-response room, built on LangGraph and LangChain.** An alert fires. Four
specialist agents investigate in parallel, a skeptic tries to break their theory, and the graph
stops until a human approves a fix. Then it checks the telemetry to see whether the fix held, and
if it didn't, it goes back to work.

![An incident from alert to recovery: agents investigate, the skeptic objects, a human approves, the error rate falls](docs/demo.gif)

**[Try the live demo](https://thefirebreak.netlify.app)**. It replays recorded runs, and you make the decisions.

Or run the real thing in a minute. No API key needed:

```bash
uv sync
uv run firebreak serve    # http://127.0.0.1:8000
```

Four outages come built in, and each has an innocent suspect standing near the scene. Approve the
wrong fix on purpose: the graph notices that it failed, treats the failure as evidence and tries
again. Then rewind to the decision and choose differently.

![A wrong rollback changes nothing, the graph loops back, and the second fix resolves the incident](docs/resolved.png)

## The graph

```mermaid
flowchart LR
    alert([Alert]) --> triage
    triage -->|Send| metrics & logs & changes & runbooks
    subgraph investigate [investigate, in parallel]
        metrics
        logs
        changes
        runbooks
    end
    investigate --> diagnose --> critique
    critique -->|not convinced| investigate
    critique -->|convinced| remediate --> approve{{approve: a human decides}}
    approve -->|asks a question| investigate
    approve -->|approves| execute --> verify
    approve -->|takes over| postmortem
    verify -->|did not hold| diagnose
    verify -->|resolved| postmortem([postmortem])
```

| Capability | Where it earns its place |
|---|---|
| Parallel fan-out with `Send` | Triage decides which specialists run and what each is asked. A reducer merges their evidence. |
| `Command` routing | Each loop is decided in the node that has the facts, next to the state change it causes. |
| `interrupt` and SQLite checkpoints | The approval gate is a real pause. Stop the server, start it a day later, and approve. |
| Time travel | Rewinding forks the checkpoint. The simulated production system is a pure function of state, so it rewinds too. |
| `create_agent` | Each specialist is a tool-calling agent with its own tools, retries and a cap on model calls. |
| Tools with `content_and_artifact` | The model reads a compact digest. The full data goes straight into the case file and never passes through a model. |
| Structured output | Every reasoning step returns a typed Pydantic object. |
| Custom retriever and chat model | BM25 search over the runbooks, and a rule-based `BaseChatModel` that runs everything offline. |
| Streaming | Task and custom events go to an append-only log, then to the browser over SSE. A reload picks up where it left off. |

## Design decisions

**Prompts ask, code enforces.** A model's output passes through
[`guardrails.py`](src/firebreak/graph/guardrails.py) before it matters:

- Evidence IDs are created by tools. A model can cite one but can't invent one: unknown citations
  are removed, and a claim with none left loses its confidence.
- A change made after the symptoms began can't be blamed for them.
- Risk is computed from the action and the service topology. The model's own opinion is ignored.
- Investigators hold read-only tools. Only `execute` can change anything, and the only way to reach
  it is through human approval.
- No model is asked whether the fix worked. `verify` reads the metric.

**Failure is a normal path.** If an investigator crashes, the case loses one viewpoint and carries
on. If the process dies mid-run, the run resumes from its last checkpoint. If three fixes fail, the
graph hands over to a human with everything it learned. All three have tests.

**The critic has a budget.** It can send investigators back, but only for a limited number of
rounds, so a stubborn model can't loop forever.

## Evaluation

Each scenario ships with ground truth that the graph never sees, including a red herring.
`firebreak eval` scores root cause, first fix and recovery. With the built-in offline model, over
five seeds of each of the four scenarios:

| | Right root cause | Right first fix | Resolved |
|---|---|---|---|
| Full graph | 20/20 | 20/20 | 20/20 |
| Critic can't ask for more evidence (`--rounds 1`) | 5/20 | 5/20 | 20/20 |

The second row shows what the loops do. Without the critic's follow-up round, the first fix is
usually wrong. The verify loop still recovers every incident, at the cost of a failed attempt.

**Read these numbers as a regression test, not a benchmark.** The offline model is a small set of
rules, and I wrote those rules knowing these four scenarios. A perfect score says the graph, tools
and guardrails work together. It says nothing about how well an LLM would do. To measure one:

```bash
FIREBREAK_MODEL=anthropic:claude-opus-5-6 uv run firebreak eval --seeds 3
```

## Using a real model

```bash
uv sync --extra anthropic     # or --extra openai
cp .env.example .env          # set FIREBREAK_MODEL
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
uv run firebreak serve
```

`FIREBREAK_MODEL` takes any `provider:model` that LangChain's `init_chat_model` understands, as long
as the model supports tool calling and JSON-schema output. Other settings are in
[`.env.example`](.env.example). To trace runs in LangSmith, set `LANGSMITH_TRACING=true` and
`LANGSMITH_API_KEY` in your shell.

## Development

```bash
uv run pytest
uv run ruff check . && uv run mypy
uv run firebreak eval --min-accuracy 1
uv run firebreak export-demo    # static, replayable build in site/
```

The tests cover crash recovery, rewinding, double-clicked approvals and invented citations. One
drives a whole incident through the real `ChatAnthropic` client against a local stand-in for the
API, which checks the request format without a key.

`export-demo` records every branch of every scenario, so the static site stays interactive with no
server. [`netlify.toml`](netlify.toml) builds it on Netlify: import the repository there, accept the
detected settings, and every push to `main` redeploys it.

There's also a container:

```bash
docker build -t firebreak . && docker run --rm -p 127.0.0.1:8000:8000 firebreak
```

```
src/firebreak/
  graph/       state, nodes, prompts, guardrails, specialist agents
  sim/         the simulated production system and its four outages
  llm/         model selection and the offline model
  knowledge/   runbooks and the BM25 retriever
  tools.py     read-only investigation tools
  service.py   background runs, resume, rewind, recovery
  api.py       FastAPI and SSE
  web/         the UI, plain ES modules with no build step
```

## Limits

- Production is simulated. Connecting real systems means replacing `World` with clients for your
  metrics, logs and deploys. The graph wouldn't change, but rewind couldn't undo real actions.
- There is no authentication. Keep it on localhost, or put it behind something that has it.
- It has not yet been run against a live hosted model, so the prompts are untuned.
- SQLite and in-process runs suit one server. Running several would need a shared checkpointer such
  as Postgres and a job queue.

## License

[MIT](LICENSE). The bundled fonts are under the [SIL Open Font License](src/firebreak/web/fonts).
