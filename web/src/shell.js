import { $ } from "./dom.js";
import { navBack, navForward, navHome, navSearch } from "./navigation.js";

/* ---- окно приложения ---- */
export function shellApi() {
  const w = /** @type {any} */ (window);
  return w.pywebview?.api;
}
export function shellCall(name, ...args) {
  const api = shellApi();
  if (!api || typeof api[name] !== "function") return Promise.resolve();
  try {
    return Promise.resolve(api[name](...args)).catch(() => {});
  } catch {
    return Promise.resolve();
  }
}
function setShellMaximized(v) {
  document.documentElement.classList.toggle("maximized", !!v);
  $("win-max").setAttribute("aria-label", v ? "Восстановить" : "Развернуть");
  $("win-max").title = v ? "Восстановить" : "Развернуть";
  const use = $("win-max").querySelector("use");
  if (use) use.setAttribute("href", v ? "#i-win-restore" : "#i-win-max");
}
function toggleShellMax() {
  shellCall("toggle_maximize").then((v) => {
    if (typeof v === "boolean") setShellMaximized(v);
  });
}
function startShellDrag(e, mode) {
  if (e.button !== 0) return;
  if (mode === "move" && document.documentElement.classList.contains("maximized")) return;
  e.preventDefault();
  shellCall("begin_drag", mode);
}
$("win-min").onclick = () => shellCall("minimize");
$("win-max").onclick = toggleShellMax;
$("win-close").onclick = () => shellCall("close");
$("tb-home").onclick = navHome;
$("tb-back").onclick = navBack;
$("tb-forward").onclick = navForward;
$("tb-search").onclick = navSearch;
$("tb-drag").addEventListener("mousedown", (e) => startShellDrag(e, "move"));
$("tb-drag").addEventListener("dblclick", toggleShellMax);
for (const grip of /** @type {NodeListOf<HTMLElement>} */ (document.querySelectorAll(".resize-grip"))) {
  grip.addEventListener("mousedown", (e) => startShellDrag(e, grip.dataset.edge));
}
