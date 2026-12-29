// Runs before the page is drawn, so the chosen theme never flashes.
(() => {
  let saved = null;
  try { saved = localStorage.getItem("aero-scout-theme"); } catch { /* storage may be blocked */ }
  const dark = saved ? saved === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
  document.documentElement.dataset.theme = dark ? "dark" : "light";
})();
