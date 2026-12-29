// Hand-drawn SVG line chart with a crosshair, alert flags and a draggable line.

import { el, svg, day, shortDay, money } from "./dom.js";

const PAD = { top: 26, right: 18, bottom: 32 };
const HANDLE = 46; // room for the drag handle, so it never covers the newest fare

export function drawChart(box, firstOptions) {
  let options = firstOptions;
  let width = 0;
  let current = null; // index of the fare being read
  let dragging = false;
  let range = null; // held still while dragging, so the scale does not run away
  const tip = el("div", { class: "tip", hidden: "" });
  const spoken = el("div", { class: "hidden-text", role: "status" });
  let picture = null;

  function scales() {
    const { points, band, line, flags = [], height = 320 } = options;
    if (!range) {
      const values = [...points.map((p) => p.price), ...flags.map((f) => f.price), ...(band ?? [])];
      let low = Math.min(...values), high = Math.max(...values);
      const room = (high - low || high * 0.2) * 0.12;
      range = [Math.max(0, low - room), high + room];
    }
    let [low, high] = range;
    if (line && !dragging) { low = Math.min(low, line); high = Math.max(high, line); }
    const ticks = niceTicks(low, high);
    const left = Math.max(...ticks.map((t) => money(t, options.currency).length)) * 8 + 14;
    const start = points[0].at, end = points[points.length - 1].at;
    const right = width - (options.drag ? HANDLE + 8 : PAD.right), bottom = height - PAD.bottom;
    return {
      height, left, right, bottom, ticks, low, high, start, end,
      x: (at) => (end === start ? (left + right) / 2 : left + ((at - start) / (end - start)) * (right - left)),
      y: (price) => bottom - ((price - low) / (high - low)) * (bottom - PAD.top),
      price: (y) => low + ((bottom - y) / (bottom - PAD.top)) * (high - low),
    };
  }

  function draw() {
    if (!width) return;
    const s = scales();
    const { points, band, flags = [], line, drag, currency } = options;
    const focused = picture?.contains(document.activeElement) ? document.activeElement.dataset.part : null;
    const parts = [];

    if (band) parts.push(svg("rect", { class: "band", x: s.left, width: s.right - s.left, y: s.y(band[1]), height: Math.max(1, s.y(band[0]) - s.y(band[1])) }));
    for (const tick of s.ticks) {
      parts.push(svg("line", { class: "grid-line", x1: s.left, x2: s.right, y1: s.y(tick), y2: s.y(tick) }));
      parts.push(svg("text", { class: "axis-text", x: s.left - 10, y: s.y(tick) + 5, "text-anchor": "end" }, money(tick, currency)));
    }
    // No more labels than days, so a short history does not repeat a date.
    const dates = Math.max(2, Math.min(width < 520 ? 3 : 6, Math.round((s.end - s.start) / 86400) + 1));
    if (shortDay(s.start) === shortDay(s.end)) parts.push(dateLabel(s.start, (s.left + s.right) / 2, "middle", s));
    else for (let i = 0; i < dates; i += 1) {
      const at = s.start + ((s.end - s.start) * i) / (dates - 1);
      parts.push(dateLabel(at, s.x(at), i === 0 ? "start" : i === dates - 1 ? "end" : "middle", s));
    }

    for (const source of ["google", "observed"]) {
      const own = points.filter((point) => point.source === source);
      if (own.length > 1) parts.push(svg("path", { class: `line ${source}`, d: own.map((p, i) => `${i ? "L" : "M"}${s.x(p.at).toFixed(1)} ${s.y(p.price).toFixed(1)}`).join("") }));
      const last = own[own.length - 1];
      if (last && (source === "observed" || own.length === 1)) parts.push(svg("circle", { class: `dot ${source}`, cx: s.x(last.at), cy: s.y(last.price), r: 5 }));
    }
    for (const flag of flags) {
      const x = s.x(flag.at), y = s.y(flag.price) - 7;
      parts.push(svg("path", { class: "flag", d: `M${x - 6} ${y - 11}h12l-6 11z` }));
    }

    if (current !== null && points[current]) {
      const point = points[current];
      parts.push(svg("line", { class: "cross", x1: s.x(point.at), x2: s.x(point.at), y1: PAD.top, y2: s.bottom }));
      parts.push(svg("circle", { class: `dot ${point.source}`, cx: s.x(point.at), cy: s.y(point.price), r: 6 }));
    }

    const children = [svg("g", { "aria-hidden": "true" }, ...parts)];
    if (line) {
      const y = Math.min(s.bottom, Math.max(PAD.top, s.y(line)));
      children.push(svg("line", { class: "target-line", x1: s.left, x2: s.right + (drag ? 8 : 0), y1: y, y2: y, "aria-hidden": "true" }));
      if (drag) children.push(handle(s, y));
    }

    // The slider sits beside the readable plot, not inside it: a slider nested
    // in another control would be hidden from screen readers.
    const plot = svg("g", { tabindex: "0", role: "img", "aria-label": options.label, "data-part": "plot" }, 
      svg("rect", { x: s.left, y: 0, width: Math.max(0, s.right - s.left), height: s.bottom, fill: "transparent" }), children.shift());
    plot.addEventListener("keydown", readKeys);
    plot.addEventListener("blur", () => { if (!redrawing) hideTip(); });
    const next = svg("svg", { viewBox: `0 0 ${width} ${s.height}`, height: s.height }, plot, ...children);
    next.addEventListener("pointermove", (event) => { if (!dragging) readAt(event); });
    next.addEventListener("pointerdown", (event) => { if (!dragging) readAt(event); });
    next.addEventListener("pointerleave", () => { if (!dragging) hideTip(); });

    redrawing = true;
    if (picture) picture.replaceWith(next); else box.prepend(next);
    picture = next;
    if (focused) picture.querySelector(`[data-part="${focused}"]`)?.focus({ preventScroll: true });
    redrawing = false;
    placeTip(s);
  }
  let redrawing = false;

  function dateLabel(at, x, anchor, s) {
    return svg("text", { class: "axis-text", x, y: s.height - 8, "text-anchor": anchor }, shortDay(at));
  }

  function handle(s, y) {
    const { drag, line, currency } = options;
    const grip = svg("g", {
      class: "handle", tabindex: "0", role: "slider", "data-part": "handle", "aria-orientation": "vertical",
      "aria-label": "Target price", "aria-valuemin": drag.step, "aria-valuemax": Math.ceil(s.high),
      "aria-valuenow": line, "aria-valuetext": money(line, currency),
    },
    svg("rect", { class: "hit", x: s.right, y: y - 22, width: HANDLE + 8, height: 44 }),
    svg("rect", { class: "grip", x: s.right + 8, y: y - 12, width: HANDLE - 6, height: 24 }),
    svg("path", { d: `M${s.right + 19} ${y - 3}h18M${s.right + 19} ${y + 3}h18` }));

    grip.addEventListener("keydown", (event) => {
      const moves = { ArrowUp: 1, ArrowRight: 1, ArrowDown: -1, ArrowLeft: -1, PageUp: 10, PageDown: -10 };
      if (!(event.key in moves)) return;
      event.preventDefault();
      move(line + moves[event.key] * drag.step);
    });
    grip.addEventListener("pointerdown", (event) => {
      event.preventDefault();
      event.stopPropagation();
      hideTip();
      grip.focus({ preventScroll: true });
      dragging = true;
      range = [s.low, s.high];
      const follow = (moveEvent) => move(s.price(moveEvent.clientY - box.getBoundingClientRect().top));
      const stop = () => {
        dragging = false;
        range = null;
        removeEventListener("pointermove", follow);
        removeEventListener("pointerup", stop);
        removeEventListener("pointercancel", stop);
        draw();
      };
      addEventListener("pointermove", follow);
      addEventListener("pointerup", stop);
      addEventListener("pointercancel", stop);
    });
    return grip;

    function move(value) {
      const top = dragging ? s.high : Infinity, floor = dragging ? Math.max(s.low, drag.step) : drag.step;
      const snapped = Math.round(Math.min(top, Math.max(floor, value)) / drag.step) * drag.step;
      if (snapped !== options.line) drag.set(snapped);
    }
  }

  function readAt(event) {
    const s = scales();
    const x = event.clientX - box.getBoundingClientRect().left;
    let best = 0;
    options.points.forEach((point, index) => {
      if (Math.abs(s.x(point.at) - x) < Math.abs(s.x(options.points[best].at) - x)) best = index;
    });
    if (best !== current) { current = best; draw(); }
  }

  function readKeys(event) {
    const last = options.points.length - 1;
    const from = current ?? last + 1;
    const next = { ArrowLeft: from - 1, ArrowRight: from + 1, Home: 0, End: last }[event.key];
    if (event.key === "Escape") return hideTip();
    if (next === undefined) return;
    event.preventDefault();
    current = Math.min(last, Math.max(0, next));
    draw();
    const point = options.points[current];
    spoken.textContent = `${day(point.at)}, ${money(point.price, options.currency)}, ${sourceName(point)}`;
  }

  function placeTip(s) {
    const point = current === null ? null : options.points[current];
    tip.hidden = !point;
    if (!point) return;
    const flag = (options.flags ?? []).some((f) => f.at === point.at);
    tip.replaceChildren(el("strong", {}, money(point.price, options.currency)), day(point.at), el("br"), sourceName(point), ...(flag ? [el("br"), "Alert"] : []));
    const x = s.x(point.at);
    const left = x + tip.offsetWidth + 14 > width ? x - tip.offsetWidth - 14 : x + 14;
    tip.style.transform = `translate(${Math.max(0, left)}px, ${PAD.top}px)`;
  }

  function hideTip() {
    if (current === null) return;
    current = null;
    draw();
  }

  box.append(tip, spoken);
  new ResizeObserver(([entry]) => {
    const next = Math.round(entry.contentRect.width);
    if (next !== width) { width = next; draw(); }
  }).observe(box);

  return (nextOptions) => { options = nextOptions; draw(); };
}

const sourceName = (point) => (point.source === "observed" ? "Your check" : "Google history");

function niceTicks(low, high) {
  const rough = (high - low) / 5;
  const power = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 2.5, 5, 10].map((n) => n * power).find((n) => n >= rough);
  const ticks = [];
  for (let tick = Math.ceil(low / step) * step; tick <= high; tick += step) ticks.push(Math.round(tick * 100) / 100);
  return ticks;
}
