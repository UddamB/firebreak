import { s } from "./dom.js";

const NODES = [
  ["triage", "Triage"],
  ["investigate", "Investigate"],
  ["diagnose", "Diagnose"],
  ["critique", "Critique"],
  ["remediate", "Propose fixes"],
  ["approve", "You decide"],
  ["execute", "Execute"],
  ["verify", "Verify recovery"],
  ["postmortem", "Postmortem"],
];
const LOOPS = [
  { from: "critique", to: "investigate", out: 26, label: "not convinced" },
  { from: "approve", to: "investigate", out: 52, label: "you ask for more" },
  { from: "verify", to: "diagnose", out: 78, label: "did not hold" },
];
const [W, STEP, BOX_W, BOX_H] = [236, 54, 142, 32];
const at = (name) => NODES.findIndex(([n]) => n === name) * STEP + 2;

export function graph(state) {
  const nodeClass = (name) => {
    const node = state.nodes[name];
    if (name === "approve" && state.pending) return "waiting";
    if (!node) return "";
    return node.running > 0 && !state.failed ? "active" : "done";
  };
  const taken = (from, to) => (state.taken.has(`${from}>${to}`) ? " taken" : "");

  const straight = NODES.slice(1).map(([name], i) => {
    const y = at(NODES[i][0]) + BOX_H;
    return [
      s("path", { class: `edge${taken(NODES[i][0], name)}`, d: `M71,${y}V${y + STEP - BOX_H - 5}` }),
      s("path", { class: "arrow", d: `M66,${y + STEP - BOX_H - 8}h10l-5,7z` }),
    ];
  });
  const loops = LOOPS.map(({ from, to, out }) => {
    const [y1, y2] = [at(from) + BOX_H / 2, at(to) + BOX_H / 2 + (from === "approve" ? 7 : from === "critique" ? -7 : 0)];
    const x = BOX_W + out;
    return [
      s("path", { class: `edge loop${taken(from, to)}`, d: `M${BOX_W},${y1}H${x - 8}q8,0 8,-8V${y2 + 8}q0,-8 -8,-8H${BOX_W + 7}` }),
      s("path", { class: "arrow", d: `M${BOX_W + 9},${y2 - 5}v10l-7,-5z` }),
    ];
  });
  // Labels go on top, so a line that has to cross one passes behind it.
  const labels = LOOPS.map(({ out, label }, i) =>
      s("text", { class: "loop-label", transform: `translate(${BOX_W + out + 13},${[at("diagnose") + 62, at("remediate") + 40, at("execute") + 10][i]}) rotate(-90)`, "text-anchor": "start" }, label));
  const boxes = NODES.map(([name, label]) => {
    const visits = state.nodes[name]?.visits ?? 0;
    return s("g", { class: nodeClass(name) },
      s("rect", { x: 1, y: at(name), width: BOX_W - 2, height: BOX_H, rx: 6 }),
      s("text", { x: 12, y: at(name) + 21 }, label),
      visits > 1 && s("text", { class: "count", x: BOX_W - 10, y: at(name) + 20, "text-anchor": "end" }, String(visits)));
  });
  return s("svg", { class: "graph", viewBox: `0 0 ${W} ${NODES.length * STEP - 18}`, role: "img", "aria-label": "Incident graph with live progress" }, straight, loops, labels, boxes);
}
