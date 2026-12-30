/** Pure state: every view is derived from the event log, so replaying the log restores the page. */

export const initial = () => ({
  seq: 0,
  alert: null,
  sli: null,
  triage: null,
  nodes: {}, // name -> {running, visits}
  taken: new Set(), // graph edges that have been walked, "from>to"
  lastNode: null,
  evidence: new Map(),
  feed: [], // rounds and beats, in order
  hypotheses: null,
  pending: null, // the approval_required event, while a decision is due
  decisionPoints: [],
  actions: [],
  verification: null,
  postmortem: null,
  failed: null,
  usage: null,
});

function round(state, n) {
  let entry = state.feed.findLast((f) => f.kind === "round" && f.n === n);
  if (!entry) {
    entry = { kind: "round", key: `round-${n}`, n, lanes: new Map() };
    state.feed.push(entry);
  }
  return entry;
}

const handlers = {
  opened(state, e) {
    state.alert = e.alert;
    state.sli = e.sli;
  },
  node_started(state, e) {
    const node = (state.nodes[e.node] ??= { running: 0, visits: 0 });
    // Parallel copies of one node count as a single visit.
    if (node.running === 0) {
      node.visits += 1;
      if (state.lastNode && state.lastNode !== e.node) state.taken.add(`${state.lastNode}>${e.node}`);
    }
    node.running += 1;
    state.lastNode = e.node;
  },
  node_finished(state, e) {
    const node = state.nodes[e.node];
    if (node) node.running = Math.max(0, node.running - 1);
  },
  triage(state, e) {
    state.triage = e.triage;
  },
  investigator_started(state, e) {
    round(state, e.round).lanes.set(e.specialist, { question: e.question, calls: 0, evidence: [], report: null });
  },
  tool_call(state, e) {
    round(state, e.round).lanes.get(e.specialist).calls += 1;
  },
  evidence(state, e) {
    const lane = round(state, e.round).lanes.get(e.specialist);
    for (const item of e.items) {
      state.evidence.set(item.id, item);
      lane.evidence.push(item.id);
    }
  },
  investigator_finished(state, e) {
    const lane = round(state, e.round).lanes.get(e.specialist);
    lane.report = e.report;
    lane.guardrails = e.guardrails;
  },
  diagnose(state, e) {
    state.hypotheses = e.diagnosis.hypotheses;
    if (e.guardrail_notes.length) state.feed.push({ kind: "guard", key: `g${e.seq}`, notes: e.guardrail_notes });
  },
  critique(state, e) {
    state.feed.push({ kind: "critique", key: `c${e.seq}`, critique: e.critique });
  },
  remediate(state, e) {
    if (e.guardrail_notes.length) state.feed.push({ kind: "guard", key: `g${e.seq}`, notes: e.guardrail_notes });
  },
  approval_required(state, e) {
    state.pending = e;
    state.decisionPoints.push(e);
    if (state.nodes.approve) state.nodes.approve.running = 0;
  },
  decision(state, e) {
    const option = state.pending?.options.find((o) => o.id === e.decision.option_id);
    // Resuming re-enters the approve node, which is the same visit.
    if (state.nodes.approve) state.nodes.approve.visits -= 1;
    state.pending = null;
    state.feed.push({ kind: "decision", key: `d${e.seq}`, decision: e.decision, label: option?.label });
  },
  execute(state, e) {
    const label = state.feed.findLast((f) => f.kind === "decision")?.label;
    state.actions.push(...e.actions.map((a) => ({ ...a, label })));
  },
  verify(state, e) {
    state.verification = e.verification;
    state.sli = e.sli;
    state.evidence.set(e.evidence.id, e.evidence);
    state.feed.push({ kind: "verify", key: `v${e.seq}`, verification: e.verification });
  },
  usage(state, e) {
    state.usage = e.models;
  },
  postmortem(state, e) {
    state.postmortem = e.postmortem;
  },
  failed(state, e) {
    state.failed = e.message;
  },
};

export function apply(state, event) {
  state.seq = event.seq;
  handlers[event.type]?.(state, event);
  return state;
}
