/** Where events come from: a running server, or recordings of one. Both share one interface. */

async function request(path, body) {
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body ?? {}),
  });
  if (!response.ok) {
    const problem = await response.json().catch(() => ({}));
    throw new Error(typeof problem.detail === "string" ? problem.detail : `Request failed (${response.status})`);
  }
  return response.status === 201 ? response.json() : null;
}

class LiveSource {
  canAsk = true;
  constructor(id) {
    this.id = id;
  }
  static async open(scenarioId) {
    return (await request("api/incidents", { scenario_id: scenarioId })).id;
  }
  follow(onEvent, onReset, onLost) {
    this.handlers = [onEvent, onReset, onLost];
    onReset();
    // EventSource reconnects by itself and sends Last-Event-ID, so no event is missed or repeated.
    this.stream = new EventSource(`api/incidents/${this.id}/events`);
    this.stream.onmessage = (message) => {
      const event = JSON.parse(message.data);
      onEvent(event);
      if (event.type === "postmortem" || event.type === "failed") this.stream.close();
    };
    this.stream.onerror = () => {
      if (this.stream.readyState === EventSource.CLOSED) onLost();
    };
  }
  close() {
    this.stream?.close();
  }
  decide(decision) {
    return request(`api/incidents/${this.id}/decision`, decision);
  }
  async rewind(seq) {
    await request(`api/incidents/${this.id}/rewind`, { seq });
    this.close();
    this.follow(...this.handlers);
  }
  async retry() {
    await request(`api/incidents/${this.id}/retry`);
    this.close();
    this.follow(...this.handlers);
  }
}

const MAX_GAP_MS = 700;

class RecordedSource {
  canAsk = false;
  constructor(scenarioId) {
    this.scenarioId = scenarioId;
  }
  async follow(onEvent, onReset, onLost) {
    this.onEvent = onEvent;
    this.onReset = onReset;
    onReset();
    try {
      const response = await fetch(`recordings/${this.scenarioId}.json`);
      if (!response.ok) throw new Error(String(response.status));
      this.path = [{ tree: await response.json(), from: 1 }];
    } catch {
      onLost();
      return;
    }
    if (!this.closed) this.#play(0);
  }
  close() {
    this.closed = true;
    clearTimeout(this.timer);
  }
  get skippable() {
    return this.playing;
  }
  skip() {
    clearTimeout(this.timer);
    this.hurry = true;
    this.#play(this.next);
  }
  #play(index) {
    const { tree, from } = this.path.at(-1);
    this.playing = index < tree.events.length;
    if (!this.playing) {
      this.hurry = false;
      return;
    }
    const gap = index === 0 ? 0 : tree.events[index].ms - tree.events[index - 1].ms;
    this.next = index;
    const step = () => {
      this.playing = index + 1 < tree.events.length;
      this.onEvent({ ...tree.events[index], seq: from + index });
      this.#play(index + 1);
    };
    if (this.hurry) step();
    else this.timer = setTimeout(step, Math.min(gap, MAX_GAP_MS));
  }
  async decide(decision) {
    const { tree, from } = this.path.at(-1);
    const branch = tree.branches[decision.option_id ?? decision.action];
    this.path.push({ tree: branch, from: from + tree.events.length });
    this.#play(0);
  }
  async rewind(seq) {
    this.onReset();
    const depth = this.path.findIndex((p) => seq < p.from + p.tree.events.length);
    this.path = this.path.slice(0, depth + 1);
    for (const { tree, from } of this.path) {
      tree.events.forEach((event, i) => this.onEvent({ ...event, seq: from + i }));
    }
  }
}

export async function connect() {
  const recorded = "recorded" in document.documentElement.dataset; // set by export-demo
  const response = await fetch(recorded ? "recordings/meta.json" : "api/meta");
  if (!response.ok) throw new Error(`backend answered ${response.status}`);
  const meta = await response.json();
  return recorded
    ? { meta, open: async (id) => id, source: (id) => new RecordedSource(id) }
    : { meta, open: LiveSource.open, source: (id) => new LiveSource(id) };
}
