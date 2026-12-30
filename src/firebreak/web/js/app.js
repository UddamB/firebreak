import { plot, sparkline } from "./chart.js";
import { $, h, put, quantity, reconcile } from "./dom.js";
import { graph } from "./graph.js";
import { connect } from "./source.js";
import { apply, initial } from "./state.js";
import { feedItems, gate, hypotheses, postmortem } from "./views.js";

let backend;
let source = null;
let state = initial();
let expanded = new Set();
let queued = false;
let drawn = {}; // last rendered signature per region
let error = "";

// -- rendering -----------------------------------------------------------------------------

function once(region, signature, draw) {
  if (drawn[region] === signature) return;
  drawn[region] = signature;
  draw();
}

function status() {
  if (state.failed) return ["bad", "Run failed", false];
  if (state.postmortem) return state.postmortem.status === "resolved" ? ["good", "Resolved", false] : ["bad", "Handed off", false];
  if (state.pending) return ["bad", "Waiting for you", true];
  const running = Object.entries(state.nodes).find(([, n]) => n.running > 0)?.[0];
  const text = {
    triage: "Triaging", investigate: "Investigating", diagnose: "Diagnosing", critique: "Challenging the diagnosis",
    remediate: "Proposing fixes", execute: "Applying the fix", verify: "Watching for recovery", postmortem: "Writing the postmortem",
  }[running];
  return ["bad", text ?? "Opening", true];
}

function changeMarks() {
  const blamed = state.hypotheses?.[0]?.change_id;
  const changes = new Map();
  for (const item of state.evidence.values()) if (item.change) changes.set(item.change.id, item.change);
  return [...changes.values()].map((c) => ({
    at: c.at_min,
    label: c.kind === "deploy" ? c.title.split(":")[0] : c.kind === "certificate" ? "certificate expired" : c.title.split(" ")[0],
    blamed: c.id === blamed,
  }));
}

function render() {
  queued = false;
  if (!state.alert) return;
  const [tone, text, live] = status();
  const { alert, triage } = state;

  once("headline", [tone, text, live, triage?.severity, Boolean(state.postmortem), error, source.skippable].join(), () => {
    put($("headline"),
      h("h1", null, alert.title[0].toUpperCase() + alert.title.slice(1)),
      h("p", { class: "status", "data-tone": tone, "data-live": live }, h("i"), text),
      h("p", null, alert.description),
      h("p", { class: "sev" }, triage?.severity ?? "",
        state.postmortem && [", ", h("button", { class: "link", onclick: () => $("postmortem").scrollIntoView({ behavior: "smooth" }) }, "read the postmortem")]),
      ...[
        error && h("p", { class: "error", role: "alert" }, error),
        state.failed && h("p", { class: "error" }, `${state.failed}. `, h("button", { class: "link", onclick: () => command(() => source.retry()) }, "Retry from the last checkpoint")),
      ].filter(Boolean));
    put($("nav"),
      h("a", { href: "#/" }, "All outages"),
      ...(source.skippable ? ["  ·  ", h("button", { class: "link", onclick: () => source.skip() }, "Skip to the decision")] : []));
    $("live").textContent = text;
  });

  const marks = changeMarks();
  const end = state.sli.points.at(-1)[0];
  once("sli", JSON.stringify([end, marks, state.actions, $("sli").clientWidth]), () => {
    const revealFrom = drawn.end != null && end > drawn.end ? drawn.end : null;
    drawn.end = end;
    // An action is drawn once its consequences are known, so the cut and the recovery land together.
    plot($("sli"), state.sli, { marks, actions: state.actions.filter((a) => a.at_min < end), revealFrom });
  });

  once("graph", JSON.stringify([state.nodes, [...state.taken], Boolean(state.pending), Boolean(state.failed)]), () =>
    put($("graph"), graph(state)));
  reconcile($("feed"), feedItems(state, expanded, schedule));
  once("hypotheses", JSON.stringify(state.hypotheses), () => put($("hypotheses"), hypotheses(state)));
  once("gate", String(state.pending?.seq ?? ""), () => {
    put($("decision"), gate(state, source, decide));
    if (state.pending) document.querySelector(".case").scrollTop = 0;
  });
  once("postmortem", JSON.stringify(state.postmortem), () => {
    put($("postmortem"), ...postmortem(state, rewind));
  });
  once("usage", JSON.stringify(state.usage), () => showMode());
}

function schedule() {
  if (!queued) {
    queued = true;
    requestAnimationFrame(render);
  }
}

function showMode() {
  const { model, recorded } = backend.meta;
  const tokens = state.usage?.reduce((n, m) => n + m.input + m.output, 0);
  const name = model === "offline" ? "Built-in rule-based model" : model;
  $("mode").textContent = `${name}${recorded ? ", recorded runs" : ""}${tokens ? `, ${tokens.toLocaleString("en-US")} tokens` : ""}`;
}

// -- commands ------------------------------------------------------------------------------

async function command(run) {
  error = "";
  try {
    await run();
  } catch (problem) {
    error = problem.message;
    drawn.gate = null; // re-enable the buttons
  }
  schedule();
}

function decide(decision) {
  for (const el of $("decision").querySelectorAll("button, input")) el.disabled = true;
  return command(() => source.decide(decision));
}

function rewind(seq) {
  scrollTo({ top: 0, behavior: "smooth" });
  return command(() => source.rewind(seq));
}

// -- routing -------------------------------------------------------------------------------

function showHome() {
  put($("nav"));
  put($("scenarios"), ...backend.meta.scenarios.map((x) => {
    const spark = h("div", { class: "spark" }, sparkline(x.sli, { width: 280, height: 92, burn: true }));
    const peak = `${quantity(x.sli.baseline, x.sli.unit)} to ${quantity(x.sli.current, x.sli.unit)}`;
    return h("li", null, h("button", { title: peak, onclick: () => command(async () => {
      location.hash = `#/incident/${await backend.open(x.id)}`;
    }) }, spark, h("strong", null, x.title), h("span", null, x.blurb)));
  }));
}

function route() {
  source?.close();
  source = null;
  const id = location.hash.match(/^#\/incident\/([\w-]+)$/)?.[1];
  $("home").hidden = Boolean(id);
  $("incident").hidden = !id;
  $("drawer").close();
  error = "";
  state = initial();
  showMode();
  if (!id) return showHome();

  source = backend.source(id);
  const reset = () => {
    state = initial();
    expanded = new Set();
    drawn = {};
  };
  source.follow(
    (event) => {
      apply(state, event);
      schedule();
    },
    reset,
    () => (location.hash = "#/"),
  );
}

$("drawer").addEventListener("click", (event) => {
  if (event.target === $("drawer")) $("drawer").close();
});
addEventListener("resize", () => state.alert && schedule());
addEventListener("hashchange", route);

try {
  backend = await connect();
  route();
} catch {
  $("home").hidden = false;
  put($("scenarios"), h("li", null, "The server is not responding. Start it with “firebreak serve” and reload."));
}
