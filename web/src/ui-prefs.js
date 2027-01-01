import { $ } from "./dom.js";
import { syncTitlebarContrast } from "./overlay.js";
import { syncOverlayMenus } from "./overlay-menu.js";
import { applyAccent, darkQuery, PREF_DEFAULTS, prefs, resolvedTheme, savePrefs } from "./prefs.js";
import { refreshAllVirtualLists } from "./virtual-list.js";

/* ---- применение настроек вида ---- */
export function applyPrefs() {
  const root = document.documentElement;
  root.dataset.theme = resolvedTheme();
  root.style.setProperty("--text-scale", String(prefs.textScale / 100));
  if (prefs.compact) root.dataset.density = "compact";
  else delete root.dataset.density;
  const ov = $("overlay");
  if (ov) {
    ov.dataset.layout = prefs.layout;
    ov.dataset.bg = prefs.bg;
  }
  syncTitlebarContrast();
  applyAccent();
  syncOverlayMenus();
  syncPrefControls();
  if (typeof refreshAllVirtualLists === "function") refreshAllVirtualLists();
}
export function setPref(key, value) {
  if (!(key in PREF_DEFAULTS) || prefs[key] === value) return;
  prefs[key] = value;
  savePrefs();
  applyPrefs();
}
function syncPrefControls() {
  const nodes = /** @type {NodeListOf<HTMLElement>} */ (document.querySelectorAll("[data-pref][data-value]"));
  for (const el of nodes) {
    const on = prefs[el.dataset.pref] === el.dataset.value;
    el.setAttribute("aria-pressed", on ? "true" : "false");
  }
  const toggles = /** @type {NodeListOf<HTMLElement>} */ (document.querySelectorAll("[data-pref-toggle]"));
  for (const el of toggles) {
    el.setAttribute("aria-checked", prefs[el.dataset.prefToggle] ? "true" : "false");
  }
  const ranges = /** @type {NodeListOf<HTMLInputElement>} */ (document.querySelectorAll("input[data-pref-range]"));
  for (const el of ranges) {
    const k = el.dataset.prefRange;
    if (document.activeElement !== el) el.value = prefs[k];
    const out = el.parentElement?.querySelector(".pref-value");
    if (out) out.textContent = `${prefs[k]}%`;
  }
}
if (typeof darkQuery.addEventListener === "function") {
  darkQuery.addEventListener("change", () => {
    if (prefs.theme === "system") applyPrefs();
  });
} else if (typeof darkQuery.addListener === "function") {
  darkQuery.addListener(() => {
    if (prefs.theme === "system") applyPrefs();
  });
}
