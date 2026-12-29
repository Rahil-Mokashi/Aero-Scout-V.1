import { drawChart } from "./chart.js";
import { el, svg, day, dateOnly, ago, money, ICONS } from "./dom.js";

const main = document.getElementById("main");
const stillMotion = matchMedia("(prefers-reduced-motion: reduce)");
let shownFares = new Map(); // what the board last showed, so only changes flip
let visit = 0; // drops answers that arrive after the person has moved on

async function load(path, signal) {
  const response = await fetch(path, { signal });
  if (response.ok) return response.json();
  let detail = "";
  try { detail = (await response.json()).detail; } catch { /* not JSON */ }
  const error = new Error(typeof detail === "string" && detail ? detail : "The dashboard could not answer.");
  error.status = response.status;
  throw error;
}

function show(title, ...nodes) {
  document.title = `${title} | Aero Scout`;
  main.replaceChildren(...nodes);
}

function showError(error, retry) {
  const offline = error instanceof TypeError;
  const button = el("button", { type: "button", class: "button" }, "Try again");
  button.addEventListener("click", retry);
  show("Problem", el("div", { class: "notice", role: "alert" },
    el("h1", {}, offline ? "The dashboard has stopped" : "This page could not be shown"),
    el("p", {}, offline
      ? "The local server is not answering. Start it again in your terminal, then try again."
      : error.message),
    error.status === 404 ? el("p", {}, el("a", { href: "#/" }, "Back to departures")) : button));
}

function verdictMark(verdict) {
  const kind = { Low: "low", High: "high", Typical: "typical" }[verdict.label] ?? "unknown";
  return el("span", { class: `verdict ${kind}` },
    svg("svg", { viewBox: "0 0 12 12", "aria-hidden": "true" }, svg("path", { d: ICONS[kind] })),
    verdict.label);
}

// Split-flap board

function flaps(text, kind = "") {
  const cells = [...text].map((char) =>
    el("span", { class: `flap ${kind} ${/[.,\s]/.test(char) ? "narrow" : ""}` }, char));
  return el("span", { class: "flaps", "aria-hidden": "true" }, ...cells);
}

function flip(group) {
  if (stillMotion.matches) return;
  [...group.children].forEach((cell, index) => {
    const final = cell.textContent;
    if (!/[0-9A-Z]/.test(final)) return;
    const wheel = /[0-9]/.test(final) ? "0123456789" : "ABCDEFGHIJKLMNOPQRSTUVWXYZ";
    let left = 4 + index * 2;
    const timer = setInterval(() => {
      left -= 1;
      cell.textContent = left > 0 ? wheel[(wheel.indexOf(final) + wheel.length - left % wheel.length) % wheel.length] : final;
      if (left <= 0) clearInterval(timer);
    }, 45);
  });
}

function spark(values) {
  if (values.length < 2) return null;
  const low = Math.min(...values), span = Math.max(...values) - low;
  const x = (i) => (i / (values.length - 1)) * 100;
  const y = (v) => (span ? 30 - ((v - low) / span) * 26 : 17);
  return svg("svg", { class: "spark", viewBox: "0 0 100 34", preserveAspectRatio: "none", "aria-hidden": "true" },
    svg("path", { d: values.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)} ${y(v).toFixed(1)}`).join("") }));
}

function changeText(row) {
  if (row.change === null) return "First check";
  if (row.change === 0) return "No change";
  return `${row.change < 0 ? "Down" : "Up"} ${money(Math.abs(row.change), row.currency)}`;
}

function boardRow(row) {
  const place = [flaps(row.destination, "code"), el("span", {}, row.city)];
  if (row.id === null) {
    return el("li", {}, el("div", { class: "board-row" },
      el("span", { class: "place" }, ...place, el("span", { class: "hidden-text" }, row.destination)),
      el("span", { class: "leaves board-quiet" }, "Not checked yet")));
  }
  const fare = money(row.price, row.currency);
  const fareFlaps = flaps(fare);
  const before = shownFares.get(row.destination);
  if (before !== fare) flip(fareFlaps);
  shownFares.set(row.destination, fare);

  const label = `${row.destination} ${row.city}, leaves ${dateOnly(row.depart_date)}, ${fare}, `
    + `${changeText(row)} since the check before, verdict ${row.verdict.label}, checked ${ago(row.checked_at)}`;
  return el("li", {}, el("a", { class: "board-row", href: `#/trip/${row.id}`, "aria-label": label },
    el("span", { class: "place" }, ...place),
    el("span", { class: "leaves" }, dateOnly(row.depart_date)),
    el("span", { class: "fare" }, fareFlaps),
    el("span", { class: "change" }, changeText(row)),
    el("span", { class: "verdict-cell" }, verdictMark(row.verdict)),
    el("span", { class: "spark-cell" }, spark(row.spark)),
    el("span", { class: "checked board-quiet" }, ago(row.checked_at))));
}

function searchesPanel(searches) {
  const { budget } = searches;
  const used = searches.used_last_31_days;
  const usage = budget
    ? [
        el("div", { class: "meter", role: "img", "aria-label": `${used} of ${budget.monthly} searches used` }, el("div", {})),
        el("p", {}, `${used} of ${budget.monthly} used in the last 31 days. ${budget.used_last_24_hours} of ${budget.daily} used in the last 24 hours.`),
      ]
    : [el("p", {}, `${used} used in the last 31 days. No limit is set, so every route is checked each time. Set MONTHLY_SEARCH_BUDGET to add one.`)];
  if (budget) usage[0].firstChild.style.width = `${Math.min(100, (used / budget.monthly) * 100)}%`;

  return el("div", { class: "searches" },
    el("section", {}, el("h2", {}, "Searches used"), ...usage,
      el("p", { class: "quiet" }, "This is a local count. Your SerpAPI account has the official one.")),
    el("section", {}, el("h2", {}, budget ? "Next to be checked" : "Longest due a check"),
      el("ol", { class: "next" }, ...searches.next.map((check) =>
        el("li", {}, el("strong", {}, check.destination), el("span", {}, sentence(check.reason)))))));
}

const sentence = (text) => text.charAt(0).toUpperCase() + text.slice(1);

function drawBoard(data) {
  document.getElementById("demo-tag").hidden = !data.demo;
  if (!data.routes.length) {
    show("Departures", el("div", { class: "notice" },
      el("h1", {}, "No fares yet"),
      el("p", {}, data.has_history
        ? "The history file is there, but no route has been checked yet."
        : "Run a price check, and each route in your sheet will appear here. Start the check and this dashboard in the same folder, or set HISTORY_DB."),
      el("pre", {}, "python AeroScout/main.py --once"),
      el("p", {}, "To look around with made-up fares first:"),
      el("pre", {}, "python -m AeroScout.dashboard --demo")));
    return;
  }
  const origins = [...new Set(data.routes.map((row) => row.origin))];
  const latest = Math.max(...data.routes.map((row) => row.checked_at ?? 0));
  show("Departures",
    el("div", { class: "board-head" },
      el("h1", {}, `Departures from ${origins.join(" and ")}`),
      latest ? el("p", { class: "quiet" }, `Last check ${ago(latest)}`) : null),
    el("section", { class: "board", "aria-label": "Routes" },
      el("div", { class: "board-columns", "aria-hidden": "true" },
        ...["To", "Leaves", "Fare", "Since last check", "Verdict", "Your checks", "Checked"].map((name) => el("span", name === "Fare" ? { class: "fare" } : {}, name))),
      el("ol", {}, ...data.routes.map(boardRow))),
    searchesPanel(data.searches));
}

// Trip page

function fareTable(trip) {
  const rows = [...trip.points].reverse().map((point) => el("tr", {},
    el("td", {}, day(point.at)),
    el("td", {}, money(point.price, trip.currency)),
    el("td", {}, point.source === "observed" ? "Your check" : "Google history")));
  return table(rows.length === 1 ? "Show this fare as a table" : `Show all ${rows.length} fares as a table`, ["Date", "Fare", "Source"], rows);
}

function table(summary, heads, rows) {
  return el("details", {}, el("summary", {}, summary),
    el("div", { class: "table-scroll", tabindex: "0", role: "region", "aria-label": summary },
      el("table", {},
        el("thead", {}, el("tr", {}, ...heads.map((head) => el("th", { scope: "col" }, head)))),
        el("tbody", {}, ...rows))));
}

function legendItem(shape, text) {
  return el("li", {}, svg("svg", { viewBox: "0 0 24 14", "aria-hidden": "true" }, shape), text);
}

function chartLegend(trip, flagText, withBand) {
  const has = (source) => trip.points.some((point) => point.source === source);
  return el("ul", { class: "legend" },
    has("observed") && legendItem(svg("path", { class: "line observed", d: "M1 7H23" }), "Your checks"),
    has("google") && legendItem(svg("path", { class: "line google", d: "M2 7H23" }), "Google history"),
    withBand && trip.typical && legendItem(svg("rect", { class: "band", width: 24, height: 14 }), "Google's typical range"),
    flagText && legendItem(svg("path", { class: "flag", d: "M6 1h12l-6 11z" }), flagText));
}

function boardingPass(trip) {
  const stops = trip.stops === 0 ? "Nonstop" : `${trip.stops} ${trip.stops === 1 ? "stop" : "stops"}`;
  const fact = (name, value) => el("div", {}, el("dt", {}, name), el("dd", {}, value));
  const same = (other) => other.depart_date === trip.depart_date && other.return_date === trip.return_date;
  return el("section", { class: "pass" },
    el("div", { class: "pass-main" },
      el("div", { class: "pass-route" }, el("h1", {},
        el("span", { class: "airport" }, trip.origin),
        el("span", { class: "hidden-text" }, " to "),
        svg("svg", { viewBox: "0 0 48 48", "aria-hidden": "true" }, svg("use", { href: "/static/icon.svg#plane" })),
        el("span", { class: "airport" }, trip.destination))),
      el("dl", { class: "facts" },
        trip.city && fact("Destination", trip.city),
        fact("Leaves", dateOnly(trip.depart_date)),
        fact("Returns", dateOnly(trip.return_date)),
        fact("Cheapest flight", stops)),
      trip.other_trips.length ? el("p", { class: "trips" }, "Other searches on this route: ",
        ...trip.other_trips.flatMap((other, index) => [index ? ", " : "",
          el("a", { href: `#/trip/${other.id}` },
            same(other)
              ? `same dates, ${other.stop_filter === "nonstop" ? "nonstop only" : "any stops"}, ${other.currency}`
              : `${dateOnly(other.depart_date)} to ${dateOnly(other.return_date)}`)])) : null),
    el("div", { class: "stub" },
      el("p", { class: "quiet" }, `Fare checked ${ago(trip.checked_at)}`),
      el("p", { class: "stub-fare" }, money(trip.price, trip.currency)),
      verdictMark(trip.verdict),
      el("p", { class: "stub-reason" }, trip.verdict.reason)));
}

function drawTrip(trip) {
  document.getElementById("demo-tag").hidden = !trip.demo;
  const fares = el("div", { class: "chart" });
  const count = `${trip.alerts.length} ${trip.alerts.length === 1 ? "alert" : "alerts"}`;
  const flagText = !trip.alerts.length ? null : trip.demo ? `${count} (demo, nothing was sent)` : `${count} sent`;
  show(`${trip.origin} to ${trip.destination}`,
    el("a", { class: "back", href: "#/" }, "Back to departures"),
    boardingPass(trip),
    el("section", { class: "panel" },
      el("h2", {}, "How the fare has moved"),
      el("div", { class: "sheet" }, chartLegend(trip, flagText, true), fares, fareTable(trip))),
    replayPanel(trip));
  drawChart(fares, {
    points: trip.points, currency: trip.currency, band: trip.typical, flags: trip.alerts,
    label: `Fares for ${trip.origin} to ${trip.destination}. Use the left and right arrow keys to read each one.`,
  });
}

function replayPanel(trip) {
  const prices = trip.points.map((point) => point.price);
  const low = Math.min(...prices), high = Math.max(...prices);
  const step = niceStep((high - low || high) / 100);
  const values = { target: Math.round((low + (high - low) * 0.35) / step) * step, drop: 10 };
  let rule = "target";
  let request = null;

  const chartBox = el("div", { class: "chart" });
  const answer = el("div", { class: "answer", role: "status" });
  const alertTable = el("div", {});
  const input = el("input", { id: "rule-value", type: "number", inputmode: "decimal", min: "0", step: "any" });
  const inputLabel = el("label", { for: "rule-value" });
  const valueBox = el("div", { class: "value" }, inputLabel, input);
  const legendBox = el("div", {}, chartLegend(trip, "Alert this rule would send", false));

  const choices = el("div", { class: "choices" }, ...[
    ["target", "Target price"], ["new_low", "New low"], ["drop", "Percent drop"],
  ].map(([kind, name]) => {
    const radio = el("input", { type: "radio", name: "rule", value: kind });
    radio.checked = kind === rule;
    radio.addEventListener("change", () => { rule = kind; syncInput(); update(); });
    return el("label", {}, radio, el("span", {}, name));
  }));

  const chart = { draw: () => {} };
  let flags = [];

  function syncInput() {
    valueBox.hidden = rule === "new_low";
    if (rule === "new_low") return;
    inputLabel.textContent = rule === "target" ? `Alert me at (${trip.currency})` : "Alert me at this % off the first fare";
    input.value = values[rule];
  }

  function redraw() {
    const line = rule === "target" ? values.target : rule === "drop" ? trip.points[0].price * (1 - values.drop / 100) : null;
    chart.draw({
      points: trip.points, currency: trip.currency, flags, height: 260,
      line: line > 0 ? line : null,
      drag: rule === "target" ? { step, set: (value) => { values.target = value; input.value = value; redraw(); update(); } } : null,
      label: `Fares with the alerts this rule would send. Use the left and right arrow keys to read each fare.`,
    });
  }

  async function update() {
    request?.abort();
    if (rule === "target" && !(values.target > 0)) return reject("Enter a price above 0.");
    if (rule === "drop" && !(values.drop > 0 && values.drop < 100)) return reject("Enter a percentage between 0 and 100.");
    request = new AbortController();
    const query = new URLSearchParams({ rule });
    if (rule !== "new_low") query.set("value", values[rule]);
    try {
      const reply = await load(`/api/trips/${trip.id}/replay?${query}`, request.signal);
      flags = reply.alerts.map((alert) => ({ at: Date.parse(alert.at) / 1000, price: alert.price }));
      explain(reply);
      redraw();
    } catch (error) {
      if (error.name === "AbortError") return;
      reject(error.status === 422 ? error.message : "The replay could not be worked out. Check that the dashboard is still running.");
    }
  }

  function reject(message) {
    flags = [];
    answer.replaceChildren(el("strong", {}, message));
    alertTable.replaceChildren();
    redraw();
  }

  function explain(reply) {
    const count = reply.alert_count;
    const lowest = `The lowest fare seen was ${money(reply.lowest.price, trip.currency)} on ${day(Date.parse(reply.lowest.at) / 1000)}.`;
    const sample = `Based on ${reply.sample.size} ${reply.sample.size === 1 ? "fare" : "fares"}: ${reply.sample.observed} of your checks and ${reply.sample.google} from Google. ${reply.caveat}`;
    if (!count) {
      answer.replaceChildren(el("strong", {}, "No alert would have been sent."), el("p", {}, lowest), el("p", { class: "quiet" }, sample));
      alertTable.replaceChildren();
      return;
    }
    const first = reply.alerts[0];
    const gap = reply.first_alert_above_lowest;
    answer.replaceChildren(
      el("strong", {}, `${count} ${count === 1 ? "alert" : "alerts"}, ${count === 1 ? "" : "the first "}on ${day(Date.parse(first.at) / 1000)} at ${money(first.price, trip.currency)}.`),
      el("p", {}, gap ? `${lowest} The first alert was ${money(gap, trip.currency)} above it.` : "That was also the lowest fare seen."),
      el("p", { class: "quiet" }, sample));
    const wasOpen = alertTable.querySelector("details")?.open;
    alertTable.replaceChildren(table("Show these alerts as a table", ["Date", "Fare"], reply.alerts.map((alert) =>
      el("tr", {}, el("td", {}, day(Date.parse(alert.at) / 1000)), el("td", {}, money(alert.price, trip.currency))))));
    if (wasOpen) alertTable.querySelector("details").open = true;
  }

  input.addEventListener("input", () => {
    const value = input.valueAsNumber;
    values[rule] = Number.isFinite(value) ? value : 0;
    redraw();
    update();
  });

  // The chart needs its width, so it is drawn once the panel is on the page.
  queueMicrotask(() => {
    chart.draw = drawChart(chartBox, { points: trip.points, currency: trip.currency, flags: [], height: 260, label: "" });
    redraw();
    update();
  });
  syncInput();

  return el("section", { class: "panel" },
    el("h2", {}, "Alert Replay"),
    el("p", {}, "Pick a rule and see when it would have alerted you on the fares stored so far. For a target price, drag the orange line."),
    el("div", { class: "sheet" },
      el("div", { class: "controls" }, el("fieldset", {}, el("legend", {}, "Alert me when the fare hits a"), choices), valueBox),
      answer, legendBox, chartBox, alertTable));
}

function niceStep(rough) {
  const power = 10 ** Math.floor(Math.log10(rough));
  return Math.max([1, 2, 5, 10].map((n) => n * power).find((n) => n >= rough), 1);
}

// Pages

async function route({ keepFocus = false } = {}) {
  const mine = ++visit;
  const trip = location.hash.match(/^#\/trip\/(\d+)$/);
  try {
    const data = await load(trip ? `/api/trips/${trip[1]}` : "/api/overview");
    if (mine !== visit) return;
    (trip ? drawTrip : drawBoard)(data);
  } catch (error) {
    if (mine !== visit) return;
    showError(error, () => route());
  }
  if (!keepFocus) { main.focus({ preventScroll: true }); scrollTo(0, 0); }
}

addEventListener("hashchange", () => { if (location.hash !== "#main") route(); });

// The board follows a check running in the background. Trip pages stay still,
// so nothing moves while a rule is being tried.
setInterval(() => {
  const onBoard = !/^#\/trip\//.test(location.hash);
  if (onBoard && document.visibilityState === "visible" && !main.contains(document.activeElement?.closest("a, button"))) {
    route({ keepFocus: true });
  }
}, 60_000);

const themeButton = document.getElementById("theme");
function paintTheme() {
  themeButton.textContent = document.documentElement.dataset.theme === "dark" ? "Light theme" : "Dark theme";
}
themeButton.addEventListener("click", () => {
  const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  try { localStorage.setItem("aero-scout-theme", next); } catch { /* storage may be blocked */ }
  paintTheme();
});
paintTheme();
route({ keepFocus: true });
