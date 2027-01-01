import { control } from "./api.js";
import { $ } from "./dom.js";
import { clampNum, volText } from "./format.js";
import { store } from "./state.js";
import { toast } from "./toast.js";

/* ---- громкость и звук ---- */
export function setVolLabels(value, max) {
  const txt = volText(value, max);
  for (const id of ["vol-pct", "ov-vol-pct"]) {
    const el = $(id);
    if (el) el.textContent = txt;
  }
  updateMuteButtons(value == null ? null : +value);
}
export const MUTE_BTNS = ["np-mute", "ov-mute-inline"];
const VOL_INPUTS = ["vol", "ov-vol"];
let localVol = null,
  localVolAt = 0,
  volSendTimer = 0,
  volBeforeMute = 50;
export function volumeInputs() {
  return VOL_INPUTS.map($).filter(Boolean);
}
function maxVolume() {
  return store.state.device?.max_volume || 100;
}
function updateMuteButtons(value) {
  const muted = value != null && +value <= 0;
  const label = muted ? "Включить звук" : "Выключить звук";
  for (const id of MUTE_BTNS) {
    const b = $(id);
    if (!b) continue;
    b.setAttribute("aria-pressed", muted ? "true" : "false");
    b.setAttribute("aria-label", label);
    b.title = `${label} (M)`;
    const use = b.querySelector("use");
    if (use) use.setAttribute("href", muted ? "#i-vol-mute" : "#i-vol");
  }
}
function applyLocalVolume(value, vmax) {
  vmax = vmax || maxVolume();
  const v = clampNum(Math.round(+value || 0), 0, vmax);
  for (const el of volumeInputs()) {
    el.max = vmax;
    el.value = v;
    setFill(el);
    el.setAttribute("aria-valuetext", volText(v, vmax));
  }
  setVolLabels(v, vmax);
  localVol = v;
  localVolAt = Date.now();
  return v;
}
function scheduleVolumeSend(value, delay) {
  clearTimeout(volSendTimer);
  volSendTimer = setTimeout(
    () => {
      volSendTimer = 0;
      control("volume", value);
    },
    delay == null ? 120 : delay,
  );
}
export function stepVolume(delta) {
  if (!store.state.connected) return;
  const vmax = maxVolume();
  const cur = +$("vol").value;
  const base = Number.isFinite(cur) ? cur : store.state.volume || 0;
  const val = applyLocalVolume(base + delta, vmax);
  scheduleVolumeSend(val, 90);
}
export function toggleMute() {
  if (!store.state.connected) return;
  const vmax = maxVolume();
  const cur = +$("vol").value || 0;
  let next;
  if (cur > 0) {
    volBeforeMute = cur;
    next = 0;
    toast("Звук выключен");
  } else {
    next = volBeforeMute > 0 ? Math.min(volBeforeMute, vmax) : Math.round(vmax * 0.4);
    toast("Звук включён");
  }
  applyLocalVolume(next, vmax);
  scheduleVolumeSend(next, 0);
}
export function setFill(r) {
  r.style.setProperty("--fill", `${r.max > 0 ? (r.value / r.max) * 100 : 0}%`);
}

export function displayVolume(volume) {
  if (localVol != null && volume === localVol) localVol = null;
  return localVol != null && Date.now() - localVolAt < 1500 ? localVol : volume;
}
function bindVol(id) {
  const v = $(id);
  if (!v) return;
  v.addEventListener("input", () => {
    const val = applyLocalVolume(+v.value, +v.max || maxVolume());
    scheduleVolumeSend(val, 150);
  });
}
bindVol("vol");
bindVol("ov-vol");
for (const id of MUTE_BTNS) {
  const b = $(id);
  if (b) b.onclick = toggleMute;
}
