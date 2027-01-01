import { api } from "./api.js";
import { $ } from "./dom.js";
import { syncOverlayAnimation } from "./overlay-menu.js";
import { store } from "./state.js";

export function errText(e) {
  if (
    /refused|timed out|unreachable|no route|getaddrinfo|network is down|host is down|10060|10061|10064|10065|отверг|время ожидания|недоступ|не установлено/i.test(
      e,
    )
  )
    return "Плеер недоступен - включите его и проверьте, что ПК и плеер в одной Wi-Fi сети.";
  return e;
}
export function deviceName(d) {
  const maker = (d.manufacturer || "").trim();
  const model = (d.model || "").trim();
  if (!maker) return model;
  if (!model || maker.toLowerCase().includes(model.toLowerCase())) return maker;
  return `${maker} ${model}`;
}
export function paintStatus(linked, connecting) {
  const cls = store.bridgeUp ? (linked ? " on" : connecting ? " busy" : "") : " off";
  const st = $("status"),
    st2 = $("status2"),
    nameEl = $("status-name");
  if (st.className !== `status${cls}`) st.className = `status${cls}`;
  if (st2.className !== `st${cls}`) st2.className = `st${cls}`;
  const d = store.state.device || {};
  const name = linked
    ? deviceName(d) || store.state.host
    : connecting
      ? `Подключение к ${store.state.host}…`
      : "Не подключено";
  const shown = store.bridgeUp ? name : "Нет связи с приложением";
  if (nameEl.textContent !== shown) nameEl.textContent = shown; // не дёргаем live-region зря
  const tip = store.bridgeUp ? "" : "Связь с локальным мостом потеряна - переподключаюсь…";
  if (st.title !== tip) st.title = tip;
  const tip2 = store.bridgeUp ? name : "Нет связи с приложением";
  if (st2.title !== tip2) st2.title = tip2;
}
/* ---- подключение ---- */
let connectBusy = false;
function setConnectBusy(busy) {
  connectBusy = busy;
  const form = $("connect-form");
  form.classList.toggle("busy", busy);
  form.setAttribute("aria-busy", busy ? "true" : "false");
  const btn = form.querySelector('button[type="submit"]');
  if (btn) {
    btn.disabled = busy;
    btn.textContent = busy ? "Подключаю…" : "Подключить";
  }
  $("host").disabled = busy;
  for (const b of $("found").querySelectorAll("button")) b.disabled = busy;
}
async function connectHost(host) {
  host = (host || "").trim();
  if (!host || connectBusy) return;
  $("conn-err").textContent = "";
  setConnectBusy(true);
  try {
    await api("/api/connect", { host });
  } catch (e) {
    /* подробности подключения приходят в состоянии; ошибки ввода показываем сразу */
    const msg = e?.message || "";
    if (msg && !/^HTTP \d+$/.test(msg)) $("conn-err").textContent = errText(msg);
  } finally {
    setConnectBusy(false);
  }
}
$("connect-form").addEventListener("submit", (e) => {
  e.preventDefault();
  connectHost($("host").value);
});

let scanSeq = 0,
  scanBusy = false,
  scanTimer = 0,
  scanListKey = null,
  scanHintKey = null;
function canScan() {
  return store.bridgeUp && !document.hidden && !store.state.connected && !store.state.connecting;
}
export function stopScan() {
  clearTimeout(scanTimer);
  scanTimer = 0;
  scanSeq++;
  scanBusy = false;
}
function renderFoundDevices(devices, errors) {
  const key = devices.map((d) => `${d.host || ""}\u0001${d.name || ""}`).join("\n");
  if (key !== scanListKey) {
    scanListKey = key;
    const ul = $("found");
    const active = /** @type {HTMLElement} */ (document.activeElement);
    const focusedHost = ul.contains(active) && active.dataset ? active.dataset.host : null;
    ul.replaceChildren();
    for (const dv of devices) {
      const li = document.createElement("li"),
        b = document.createElement("button");
      b.type = "button";
      b.dataset.host = dv.host;
      b.disabled = connectBusy;
      const name = document.createElement("span"),
        host = document.createElement("span");
      name.className = "fname";
      name.textContent = dv.name;
      host.className = "fhost";
      host.textContent = dv.host;
      b.append(name, host);
      b.onclick = () => {
        $("host").value = dv.host;
        connectHost(dv.host);
      };
      li.append(b);
      ul.append(li);
    }
    if (focusedHost) {
      const again = Array.from(ul.querySelectorAll("button")).find((b) => b.dataset.host === focusedHost);
      if (again) again.focus();
    }
  }
  const hint = devices.length
    ? ""
    : errors.length
      ? "Автообнаружение недоступно здесь - введите адрес плеера вручную."
      : "Ищем плееры в сети…";
  if (hint !== scanHintKey) {
    scanHintKey = hint;
    $("scan-hint").textContent = hint;
  }
}
async function scan() {
  if (!canScan() || scanBusy) return;
  const seq = ++scanSeq;
  scanBusy = true;
  clearTimeout(scanTimer);
  scanTimer = 0;
  try {
    const r = await api("/api/devices", undefined, 8000);
    if (seq !== scanSeq || !canScan()) return; // устаревший ответ
    renderFoundDevices(Array.isArray(r.devices) ? r.devices : [], Array.isArray(r.errors) ? r.errors : []);
  } catch {
    /* мост недоступен: EventSource переподключится */
  } finally {
    if (seq === scanSeq) {
      scanBusy = false;
      if (canScan()) scanTimer = setTimeout(scan, 4000);
    }
  }
}
export function updateScan() {
  if (!canScan()) {
    stopScan();
    return;
  }
  if (!scanTimer && !scanBusy) scan();
}
document.addEventListener("visibilitychange", () => {
  if (document.hidden) stopScan();
  else updateScan();
  syncOverlayAnimation();
});
updateScan();
