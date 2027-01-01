import { control } from "./api.js";
import { $ } from "./dom.js";
import { openHelp } from "./help.js";
import { setOverlay } from "./overlay.js";
import { OVERLAY_BGS, OVERLAY_LAYOUTS, prefs } from "./prefs.js";
import { store } from "./state.js";
import { setPref } from "./ui-prefs.js";
import { stepVolume } from "./volume.js";

/* ---- меню оформления и жесты развёрнутого плеера ---- */
let ovPop = null;
function setOverlayPop(open) {
  const next = open ? "menu" : null;
  if (ovPop === next) return;
  ovPop = next;
  const btn = $("ov-menu");
  if (btn) btn.setAttribute("aria-expanded", ovPop ? "true" : "false");
  const pop = $("ov-pop-menu");
  if (pop) pop.hidden = !ovPop;
}
export function closeOverlayPops() {
  setOverlayPop(false);
}
export function syncOverlayAnimation() {
  const ov = $("overlay");
  if (!ov) return;
  ov.classList.toggle("ov-paused", !!document.hidden || store.state.play_state !== 1);
}
export function overlayOptionButton(group, opt) {
  const b = document.createElement("button");
  b.type = "button";
  b.className = "ov-opt";
  b.dataset.pref = group;
  b.dataset.value = opt.id;
  b.setAttribute("aria-pressed", prefs[group] === opt.id ? "true" : "false");
  b.title = opt.name;
  const mini = document.createElement("span");
  mini.className = `mini ${opt.mini}`;
  mini.setAttribute("aria-hidden", "true");
  const name = document.createElement("span");
  name.textContent = opt.name;
  b.append(mini, name);
  b.onclick = () => setPref(group, opt.id);
  return b;
}
function buildOverlayMenus() {
  const layout = $("ov-layout-opts"),
    bg = $("ov-bg-opts");
  if (layout && !layout.childElementCount) {
    for (const opt of OVERLAY_LAYOUTS) layout.append(overlayOptionButton("layout", opt));
  }
  if (bg && !bg.childElementCount) {
    for (const opt of OVERLAY_BGS) bg.append(overlayOptionButton("bg", opt));
  }
}
export function syncOverlayMenus() {
  const layout = OVERLAY_LAYOUTS.find((o) => o.id === prefs.layout);
  const bg = OVERLAY_BGS.find((o) => o.id === prefs.bg);
  const btn = $("ov-menu");
  if (!btn) return;
  const parts = [];
  if (layout) parts.push(`раскладка: ${layout.name}`);
  if (bg) parts.push(`фон: ${bg.name}`);
  btn.title = `Оформление${parts.length ? ` (${parts.join(", ")})` : ""}`;
}
let wheelSum = 0,
  wheelAt = 0;
function onOverlayWheel(e) {
  const ov = $("overlay");
  if (!ov || ov.hidden) return;
  e.preventDefault();
  if (!store.state.connected) return;
  const dy = e.deltaY * (e.deltaMode === 1 ? 33 : e.deltaMode === 2 ? 400 : 1);
  if (dy < 0 !== wheelSum < 0) wheelSum = 0;
  wheelSum += dy;
  const now = performance.now();
  if (Math.abs(wheelSum) >= 90 && now - wheelAt > 90) {
    stepVolume(wheelSum < 0 ? 5 : -5);
    wheelSum = 0;
    wheelAt = now;
  }
}
let ovSwipe = null;
export function initOverlayUI() {
  buildOverlayMenus();
  const menuBtn = $("ov-menu");
  if (menuBtn) menuBtn.onclick = () => setOverlayPop(!ovPop);
  const helpBtn = $("ov-help");
  if (helpBtn)
    helpBtn.onclick = () => {
      closeOverlayPops();
      openHelp();
    };
  const ov = $("overlay");
  ov.addEventListener("wheel", onOverlayWheel, { passive: false });
  ov.addEventListener("pointerdown", (e) => {
    if (e.pointerType !== "touch" || !e.target.closest) return;
    if (e.target.closest("input, .ov-menu, .ov-pop, .ov-close")) return;
    ovSwipe = { x: e.clientX, y: e.clientY, t: performance.now(), id: e.pointerId };
  });
  ov.addEventListener("pointerup", (e) => {
    if (!ovSwipe || e.pointerId !== ovSwipe.id) return;
    const dx = e.clientX - ovSwipe.x,
      dy = e.clientY - ovSwipe.y;
    const dt = performance.now() - ovSwipe.t;
    ovSwipe = null;
    if (dt > 800) return;
    const ax = Math.abs(dx),
      ay = Math.abs(dy);
    if (ax > 56 && ax > ay * 1.35) {
      if (store.state.connected) control(dx < 0 ? "next" : "prev");
    } else if (dy > 72 && ay > ax * 1.25) {
      setOverlay(false);
    }
  });
  ov.addEventListener("pointercancel", () => {
    ovSwipe = null;
  });
}

export function isOverlayPopOpen() {
  return !!ovPop;
}
