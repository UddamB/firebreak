import { h, minute, quantity, s } from "./dom.js";

const PAD = { top: 46, right: 20, bottom: 26, left: 52 };

function niceMax(value) {
  const magnitude = 10 ** Math.floor(Math.log10(value));
  return [1, 2, 2.5, 5, 10].map((m) => m * magnitude).find((m) => m >= value);
}

const pathOf = (points, x, y) => points.map(([t, v], i) => `${i ? "L" : "M"}${x(t).toFixed(1)},${y(v).toFixed(1)}`).join("");

export function sparkline(series, { width = 62, height = 20, burn = false } = {}) {
  const values = series.points.map((p) => p[1]);
  const [min, max] = [Math.min(...values), Math.max(...values)];
  const span = Math.max(max - min, Math.abs(series.baseline) * 0.4) || 1;
  const [t0, t1] = [series.points[0][0], series.points.at(-1)[0]];
  const x = (t) => ((t - t0) / (t1 - t0)) * width;
  const y = (v) => height - 2 - ((v - min) / span) * (height - 4);
  const line = pathOf(series.points, x, y);
  return s("svg", { class: "chart", viewBox: `0 0 ${width} ${height}`, preserveAspectRatio: "none", "aria-hidden": "true", style: `height:${height}px` },
    burn && s("path", { class: "burn", d: `${line}L${width},${height}L0,${height}Z` }),
    s("path", { class: "line", d: line, "vector-effect": "non-scaling-stroke", style: burn ? "" : "stroke-width:1.5" }));
}

/** Place labels left to right, moving one down a row when it would run into its neighbour. */
function layoutLabels(marks, x, right) {
  const rows = [-Infinity, -Infinity];
  return marks
    .toSorted((a, b) => a.at - b.at)
    .map((mark) => {
      const width = mark.label.length * 6.3 + 14;
      const flip = x(mark.at) + width > right;
      const start = flip ? x(mark.at) - width : x(mark.at);
      const row = start > rows[0] ? 0 : start > rows[1] ? 1 : -1;
      if (row >= 0) rows[row] = start + width;
      return { ...mark, row, flip };
    });
}

/**
 * The main chart. Each approved action cuts a literal gap through the plot: the firebreak.
 * `marks` are changes [{at, label, blamed}], `actions` are [{at_min, label}].
 */
export function plot(host, series, { marks = [], actions = [], height = 240, revealFrom = null } = {}) {
  const width = Math.max(300, host.clientWidth);
  const points = series.points;
  const end = Math.max(points.at(-1)[0], 0);
  const top = niceMax(Math.max(...points.map((p) => p[1]), series.threshold ?? 0) * 1.05);
  const right = width - PAD.right;
  const bottom = height - PAD.bottom;
  const x = (t) => PAD.left + ((t + 60) / (end + 60)) * (right - PAD.left);
  const y = (v) => bottom - (v / top) * (bottom - PAD.top);

  const line = pathOf(points, x, y);
  const uid = `c${Math.random().toString(36).slice(2, 8)}`;
  const limit = series.threshold;
  const tickEvery = width < 560 ? 30 : 15;
  const ticks = [];
  for (let t = -60; t <= end; t += tickEvery) ticks.push(t);
  const placed = layoutLabels(marks.filter((m) => m.at >= -60), x, right);
  const last = points.at(-1);

  const reveal = s("rect", { x: 0, y: 0, width, height });
  const cross = s("line", { class: "cross", y1: PAD.top, y2: bottom, visibility: "hidden" });
  const svg = s("svg", {
    class: "chart", viewBox: `0 0 ${width} ${height}`, height, role: "img",
    "aria-label": `${series.service} ${series.metric}: ${quantity(series.current, series.unit)} now, baseline ${quantity(series.baseline, series.unit)}`,
  },
    s("defs", null,
      s("clipPath", { id: `${uid}r` }, reveal),
      limit != null && s("clipPath", { id: `${uid}l` }, s("rect", { x: 0, y: 0, width, height: y(limit) }))),
    [0, top / 2, top].map((v) => [
      s("line", { class: "grid", x1: PAD.left, x2: right, y1: y(v), y2: y(v) }),
      s("text", { x: PAD.left - 8, y: y(v) + 4, "text-anchor": "end" }, v.toLocaleString("en-US")),
    ]),
    ticks.map((t) => s("text", { x: x(t), y: height - 6, "text-anchor": t === end ? "end" : t === -60 ? "start" : "middle" }, t === 0 && width >= 560 ? "Alert" : minute(t))),
    s("g", { "clip-path": `url(#${uid}r)` },
      limit != null && s("path", { class: "burn", "clip-path": `url(#${uid}l)`, d: `${line}L${x(last[0])},${y(limit)}L${x(points[0][0])},${y(limit)}Z` }),
      limit != null && [
        s("line", { class: "limit", x1: PAD.left, x2: right, y1: y(limit), y2: y(limit) }),
        s("text", { x: PAD.left + 6, y: y(limit) - 6 }, `Threshold ${quantity(limit, series.unit)}`),
      ],
      s("path", { class: "line", d: line }),
      actions.map((a) => s("g", { class: "act" },
        s("rect", { class: "cut", x: x(a.at_min) - 4, y: PAD.top - 2, width: 8, height: bottom - PAD.top + 1 }),
        s("text", { x: x(a.at_min) + 8, y: PAD.top + 10 }, width < 560 ? "" : a.label))),
      s("circle", { class: "now", cx: x(last[0]), cy: y(last[1]), r: 5 })),
    placed.map((m) => s("g", { class: m.blamed ? "blamed" : "" },
      s("line", { class: "tick", x1: x(m.at), x2: x(m.at), y1: m.row === 1 ? 26 : 10, y2: m.blamed ? bottom : PAD.top + 8 }),
      s("circle", { class: "tick-dot", cx: x(m.at), cy: m.row === 1 ? 26 : 10, r: 4 }),
      m.row >= 0 && s("text", { x: x(m.at) + (m.flip ? -8 : 8), y: m.row === 1 ? 30 : 14, "text-anchor": m.flip ? "end" : "start" }, m.label),
      s("title", null, `${m.label}, ${minute(m.at)}`))),
    cross);

  const tip = h("div", { class: "tip", hidden: true });
  svg.addEventListener("pointermove", (event) => {
    const box = svg.getBoundingClientRect();
    const t = ((event.clientX - box.left - PAD.left) / (right - PAD.left)) * (end + 60) - 60;
    const nearest = points.reduce((a, b) => (Math.abs(b[0] - t) < Math.abs(a[0] - t) ? b : a));
    const px = x(nearest[0]);
    cross.setAttribute("x1", px);
    cross.setAttribute("x2", px);
    cross.setAttribute("visibility", "visible");
    tip.hidden = false;
    tip.replaceChildren(h("b", null, quantity(nearest[1], series.unit)), ` at ${minute(nearest[0])}`);
    tip.style.transform = `translate(${px > width - 150 ? px - tip.offsetWidth - 10 : px + 10}px, ${y(nearest[1]) - 14}px)`;
  });
  svg.addEventListener("pointerleave", () => {
    tip.hidden = true;
    cross.setAttribute("visibility", "hidden");
  });

  host.replaceChildren(svg, tip);

  if (revealFrom != null && !matchMedia("(prefers-reduced-motion: reduce)").matches) {
    const [from, to, start] = [x(revealFrom), width, performance.now()];
    const frame = (now) => {
      const p = Math.min(1, (now - start) / 1600);
      reveal.setAttribute("width", from + (to - from) * p);
      if (p < 1) requestAnimationFrame(frame);
    };
    reveal.setAttribute("width", from);
    requestAnimationFrame(frame);
  }
}
