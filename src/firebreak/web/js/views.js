import { plot, sparkline } from "./chart.js";
import { $, h, minute, put, quantity } from "./dom.js";

const SPECIALISTS = { metrics: "Metrics", logs: "Logs", changes: "Changes", runbooks: "Runbooks" };
const VISIBLE_ITEMS = 5;

// -- evidence ------------------------------------------------------------------------------

export function openEvidence(item) {
  const drawer = $("drawer");
  const detail = item.change?.detail;
  const host = item.series && h("div", { class: "plot" });
  put(drawer,
    h("header", null,
      h("h2", null, item.title),
      h("button", { class: "btn", onclick: () => drawer.close() }, "Close")),
    h("p", { class: "meta mono" }, `${item.id}  ${item.tool}  ${item.service}`),
    h("p", { class: "text" }, detail ? item.summary.split(" Detail: ")[0] : item.summary),
    detail && h("div", { class: "diff mono", tabindex: "0" },
      detail.split("\n").map((line) => h("div", { class: line.startsWith("+") ? "add" : line.startsWith("-") ? "del" : "" }, line))),
    host,
    item.series && h("details", null,
      h("summary", null, "View as table"),
      h("table", null,
        h("thead", null, h("tr", null, h("th", null, "Time"), h("th", null, item.series.metric))),
        h("tbody", null, item.series.points.map(([t, v]) => h("tr", null, h("td", null, minute(t)), h("td", null, quantity(v, item.series.unit))))))));
  drawer.showModal();
  if (host) plot(host, item.series, { height: 230 });
}

const cite = (state, id) => {
  const item = state.evidence.get(id);
  return h("button", { class: "cite mono", title: item?.title, disabled: !item, onclick: () => item && openEvidence(item) }, id);
};

// -- feed ----------------------------------------------------------------------------------

function evidenceRow(item) {
  const quiet = !item.abnormal && item.kind !== "change" && item.kind !== "runbook";
  const label = item.kind === "change" ? `${item.title}, ${minute(item.change.at_min)}` : item.title;
  return h("button", { class: `item${quiet ? " quiet" : ""}`, title: item.summary, onclick: () => openEvidence(item) },
    h("span", null, label),
    item.series ? sparkline(item.series) : h("span", { class: "mono" }, item.kind === "log" ? item.summary.match(/×[\d,]+/)?.[0] : ""));
}

/** Later, fuller observations of the same change replace the earlier one. Loudest first. */
function rank(items) {
  const unique = new Map(items.map((i) => [i.change?.id ?? i.id, i]));
  return [...unique.values()]
    .filter((i) => i.kind !== "topology")
    .sort((a, b) => Number(b.abnormal) - Number(a.abnormal));
}

function lane(state, name, data, expanded, onExpand) {
  const items = rank(data.evidence.map((id) => state.evidence.get(id)));
  const shown = expanded ? items : items.slice(0, VISIBLE_ITEMS);
  const calls = `${data.calls} call${data.calls === 1 ? "" : "s"}`;
  return h("section", { class: "lane" },
    h("h4", null, SPECIALISTS[name], h("span", null, data.report ? calls : data.calls ? `${calls}, working` : "thinking")),
    h("p", { class: "question" }, data.question),
    items.length > 0 && h("div", { class: "items" }, shown.map(evidenceRow)),
    items.length > shown.length && h("button", { class: "more", onclick: onExpand }, `${items.length - shown.length} more`),
    data.report && h("p", { class: "summary" }, data.report.summary),
    data.guardrails?.length > 0 && h("p", { class: "error" }, data.guardrails.join(" ")));
}

const beats = {
  critique({ critique }) {
    const accepted = critique.verdict === "accept";
    return h("article", { class: `beat${accepted ? "" : " objection"}` },
      h("h3", null, accepted ? "The skeptic accepts the diagnosis" : "The skeptic objects"),
      h("p", null, critique.reasoning),
      critique.follow_ups.length > 0 && h("ul", { class: "follow" },
        critique.follow_ups.map((f) => h("li", null, `${SPECIALISTS[f.specialist]}: ${f.question}`))));
  },
  guard({ notes }) {
    return h("article", { class: "beat" }, h("h3", null, "Guardrail stepped in"), notes.map((n) => h("p", { class: "guard" }, n)));
  },
  decision({ decision, label }) {
    const text = {
      approve: `You approved: ${label}`,
      investigate: `You asked: ${decision.note}`,
      take_over: "You took over",
    }[decision.action];
    return h("article", { class: "beat" }, h("h3", null, text));
  },
  verify({ verification }) {
    const title = { resolved: "Recovered", relapsed: "It came back", unresolved: "No recovery" }[verification.status];
    const after = verification.status === "resolved" ? "" : " That result is now evidence, and the diagnosis starts again.";
    return h("article", { class: `beat ${verification.status === "resolved" ? "good" : "objection"}` },
      h("h3", null, title), h("p", null, verification.summary + after));
  },
};

export function feedItems(state, expanded, rerender) {
  return state.feed.map((entry) => {
    if (entry.kind !== "round") {
      return { key: entry.key, sig: "1", build: () => beats[entry.kind](entry) };
    }
    const lanes = [...entry.lanes];
    const isOpen = (name) => expanded.has(`${entry.n}/${name}`);
    return {
      key: entry.key,
      sig: lanes.map(([n, l]) => [n, l.calls, l.evidence.length, Boolean(l.report), isOpen(n)]).join("|"),
      build: () => h("article", { class: "round" },
        h("header", null,
          h("h3", null, `Round ${entry.n}`),
          h("span", null, lanes.length > 1 ? `${lanes.length} specialists in parallel` : "1 specialist")),
        h("div", { class: "lanes" }, lanes.map(([name, data]) =>
          lane(state, name, data, isOpen(name), () => {
            expanded.add(`${entry.n}/${name}`);
            rerender();
          })))),
    };
  });
}

// -- case ----------------------------------------------------------------------------------

export function hypotheses(state) {
  if (!state.hypotheses) return h("p", { class: "empty" }, "Waiting for the first round of evidence.");
  if (!state.hypotheses.length) return h("p", { class: "empty" }, "Nothing explains the evidence yet.");
  return h("div", null, state.hypotheses.map((x) =>
    h("article", { class: "hypothesis" },
      h("h3", null, x.title, h("span", null, `${Math.round(x.confidence * 100)}%`)),
      h("div", { class: "meter" }, h("i", { style: `width:${x.confidence * 100}%` })),
      h("p", null, x.mechanism),
      x.supporting.length > 0 && h("div", { class: "cites" }, "For", x.supporting.map((id) => cite(state, id))),
      x.contradicting.length > 0 && h("div", { class: "cites" }, "Against", x.contradicting.map((id) => cite(state, id))))));
}

export function gate(state, source, act) {
  if (!state.pending) return null;
  const input = h("input", { name: "note", placeholder: "Were any jobs running?", "aria-label": "Question for the investigators", required: true });
  return h("section", { class: "gate" },
    h("h2", null, "Your call"),
    h("p", null, "The graph is paused at a checkpoint until you answer."),
    state.pending.options.map((o, i) => h("article", { class: "option" },
      h("header", null,
        h("h3", null, o.label),
        h("button", { class: `btn${i === 0 ? " primary" : ""}`, "aria-label": `Approve: ${o.label}`, onclick: () => act({ action: "approve", option_id: o.id }) }, "Approve")),
      h("p", null, `${o.option.rationale} ${o.option.expected_effect}`),
      h("p", { class: "risk" }, `${o.risk.tier[0].toUpperCase()}${o.risk.tier.slice(1)} risk. ${o.risk.reasons.join(". ")}.`))),
    source.canAsk && h("form", { class: "ask", onsubmit: (e) => {
      e.preventDefault();
      act({ action: "investigate", note: input.value.trim() });
    } }, input, h("button", { class: "btn" }, "Ask for evidence")),
    h("footer", null,
      source.canAsk ? "" : "Recorded run. Follow-up questions need the live app.",
      h("button", { class: "link", onclick: () => act({ action: "take_over" }) }, "Take over manually")));
}

// -- postmortem ----------------------------------------------------------------------------

export function toMarkdown({ severity, status, timeline, retrospective: r }) {
  return [
    `# ${r.title}`, "", `**${severity}**, ${status.replace("_", " ")}`, "", r.summary, "",
    "## Root cause", "", r.root_cause, "",
    "## Timeline", "", ...timeline.map((t) => `- \`${minute(t.at_min)}\` ${t.label}`), "",
    "## Contributing factors", "", ...r.contributing_factors.map((f) => `- ${f}`), "",
    "## Action items", "", ...r.action_items.map((a) => `- [ ] **${a.priority}** ${a.title}`), "",
  ].join("\n");
}

export function postmortem(state, rewind) {
  if (!state.postmortem) return [];
  const { retrospective: r, timeline } = state.postmortem;
  const copy = h("button", { class: "btn", onclick: async () => {
    await navigator.clipboard.writeText(toMarkdown(state.postmortem));
    copy.textContent = "Copied";
    setTimeout(() => (copy.textContent = "Copy as Markdown"), 1600);
  } }, "Copy as Markdown");
  return [
    h("header", { class: "pm-head" },
      h("h2", null, r.title[0].toUpperCase() + r.title.slice(1)),
      h("div", { class: "actions" },
        state.decisionPoints.map((d, i) => h("button", { class: "btn", onclick: () => rewind(d.seq) },
          state.decisionPoints.length > 1 ? `Rewind to decision ${i + 1}` : "Rewind and decide differently")),
        copy)),
    h("div", { class: "pm-body" },
      h("div", null,
        h("p", null, r.summary),
        h("h3", null, "Root cause"), h("p", null, r.root_cause),
        h("h3", null, "Contributing factors"), h("ul", { class: "plain" }, r.contributing_factors.map((f) => h("li", null, f)))),
      h("div", null,
        h("h3", null, "Timeline"),
        h("ol", { class: "timeline" }, timeline.map((t) => h("li", { "data-kind": t.kind }, h("span", { class: "mono" }, minute(t.at_min)), h("span", null, t.label)))),
        h("h3", null, "Action items"),
        h("ul", { class: "plain" }, r.action_items.map((a) => h("li", null, h("b", null, a.priority), a.title))))),
  ];
}
