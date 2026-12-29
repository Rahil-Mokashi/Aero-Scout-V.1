// Small helpers. Data always goes in as text, never as HTML.

function fill(node, attributes, children) {
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  node.append(...children.filter((child) => child !== null && child !== undefined && child !== false && child !== ""));
  return node;
}

export const el = (tag, attributes = {}, ...children) => fill(document.createElement(tag), attributes, children);
export const svg = (tag, attributes = {}, ...children) =>
  fill(document.createElementNS("http://www.w3.org/2000/svg", tag), attributes, children);

export const ICONS = {
  low: "M0 2h12L6 11z",
  high: "M0 10h12L6 1z",
  typical: "M0 3h12v2H0zM0 7h12v2H0z",
  unknown: "M6 1a5 5 0 1 0 0 10A5 5 0 0 0 6 1zm0 2a3 3 0 1 1 0 6 3 3 0 0 1 0-6z",
};

const DAY = { day: "numeric", month: "short", year: "numeric" };
export const day = (at) => new Date(at * 1000).toLocaleDateString("en-GB", DAY);
export const shortDay = (at) => new Date(at * 1000).toLocaleDateString("en-GB", { day: "numeric", month: "short" });
// Travel dates have no time zone, so keep them from sliding by a day.
export const dateOnly = (text) => new Date(`${text}T00:00:00Z`).toLocaleDateString("en-GB", { ...DAY, timeZone: "UTC" });

export function ago(at) {
  const minutes = Math.max(0, Math.round((Date.now() / 1000 - at) / 60));
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  if (minutes < 48 * 60) return `${Math.round(minutes / 60)} h ago`;
  return `${Math.round(minutes / 1440)} days ago`;
}

const formats = new Map();
export function money(value, currency) {
  const digits = Number.isInteger(value) ? 0 : 2;
  const key = `${currency}${digits}`;
  if (!formats.has(key)) {
    try {
      formats.set(key, new Intl.NumberFormat(currency === "INR" ? "en-IN" : "en", {
        style: "currency", currency, minimumFractionDigits: digits, maximumFractionDigits: digits,
      }));
    } catch {
      formats.set(key, { format: (number) => `${currency} ${number.toFixed(digits)}` });
    }
  }
  return formats.get(key).format(value);
}
