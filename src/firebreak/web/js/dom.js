const SVG = "http://www.w3.org/2000/svg";

function fill(el, attrs, children) {
  for (const [key, value] of Object.entries(attrs ?? {})) {
    if (value == null || value === false) continue;
    if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else el.setAttribute(key, value === true ? "" : value);
  }
  el.append(...present(children));
  return el;
}

// The DOM would print null and undefined as words. Strings always become text nodes, so nothing a
// model writes can become markup.
const present = (children) => children.flat(Infinity).filter((c) => c != null && c !== false);

export const put = (el, ...children) => el.replaceChildren(...present(children));

export const h = (tag, attrs, ...children) => fill(document.createElement(tag), attrs, children);
export const s = (tag, attrs, ...children) => fill(document.createElementNS(SVG, tag), attrs, children);
export const $ = (id) => document.getElementById(id);

/**
 * Reconcile a container with a list of {key, sig, build}. A child is rebuilt only when its
 * signature changes, so focus, scroll and entry animations survive a re-render.
 */
export function reconcile(container, items) {
  const existing = new Map([...container.children].map((el) => [el.dataset.key, el]));
  const next = items.map(({ key, sig, build }) => {
    const old = existing.get(key);
    if (old && old.dataset.sig === sig) return old;
    const el = build();
    el.dataset.key = key;
    el.dataset.sig = sig;
    if (!old) el.classList.add("enter");
    return el;
  });
  const same = next.length === container.children.length && next.every((el, i) => el === container.children[i]);
  if (!same) container.replaceChildren(...next);
}

export const minute = (t) => `T${t < 0 ? "−" : "+"}${Math.abs(Math.round(t))}`;

export function quantity(value, unit) {
  const digits = Math.abs(value) >= 100 ? 0 : Math.abs(value) >= 10 ? 1 : 2;
  const text = value.toLocaleString("en-US", { maximumFractionDigits: digits });
  return unit === "%" ? `${text}%` : `${text} ${unit}`;
}
