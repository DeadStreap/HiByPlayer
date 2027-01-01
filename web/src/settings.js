import { SETTINGS_VIEW } from "./constants.js";
import { $ } from "./dom.js";
import { openHelp } from "./help.js";
import { rowsVirtual } from "./lists.js";
import { stack } from "./navigation.js";
import { openOnboarding } from "./onboarding.js";
import { overlayOptionButton } from "./overlay-menu.js";
import { ACCENT_PRESETS, OVERLAY_BGS, OVERLAY_LAYOUTS, prefs, THEMES } from "./prefs.js";
import { shellApi, shellCall } from "./shell.js";
import { toast } from "./toast.js";
import { setPref } from "./ui-prefs.js";

/* ======================================================= настройки оболочки */
let shellSettings = { available: false, tray: false, autostart: false, log_path: "", log_folder: "" };
let settingsLoaded = false,
  settingsBusy = false;
function settingsApi() {
  const api = shellApi();
  return api && typeof api.get_settings === "function" ? api : null;
}
function mergeShellSettings(res) {
  if (!res || typeof res !== "object") return false;
  shellSettings = Object.assign({}, shellSettings, res, { available: true });
  return true;
}
export async function loadShellSettings() {
  const api = settingsApi();
  if (!api) {
    shellSettings = Object.assign({}, shellSettings, { available: false });
    settingsLoaded = true;
    return;
  }
  try {
    const res = await api.get_settings();
    if (!res || typeof res !== "object") {
      shellSettings = Object.assign({}, shellSettings, { available: false });
    } else {
      mergeShellSettings(res);
    }
  } catch {
    shellSettings = Object.assign({}, shellSettings, { available: false });
  }
  settingsLoaded = true;
}
export function refreshSettingsIfActive() {
  const v = stack[stack.length - 1];
  if (v && v.view === SETTINGS_VIEW) renderSettingsView();
}
async function toggleShellSetting(key, next) {
  if (settingsBusy || !shellSettings.available) return;
  settingsBusy = true;
  refreshSettingsIfActive();
  try {
    const res = await shellCall("set_setting", key, next);
    if (res?.ok && mergeShellSettings(res)) {
      toast(
        key === "tray"
          ? shellSettings.tray
            ? "Закрытие окна будет сворачивать в трей"
            : "Окно будет закрываться как обычно"
          : shellSettings.autostart
            ? "Автозапуск включён"
            : "Автозапуск выключен",
      );
    } else if (res?.error) {
      toast(res.error);
    } else {
      toast("Не удалось изменить настройку");
    }
  } catch (e) {
    toast(e.message || "Не удалось изменить настройку");
  } finally {
    settingsBusy = false;
    const v = stack[stack.length - 1];
    refreshSettingsIfActive();
    if (v && v.view === SETTINGS_VIEW) {
      const sw = $("rows").querySelector(`[data-setting="${key}"]`);
      if (sw) sw.focus({ preventScroll: true });
    }
  }
}
async function runShellCommand(name, okMsg) {
  if (!settingsApi()) return toast("Доступно только в настольном приложении HiByPlayer");
  if (name === "clear_log" && !window.confirm("Очистить лог ошибок?")) return;
  try {
    const res = await shellCall(name);
    if (!res || res.ok === false) {
      toast(res?.error || "Не удалось выполнить действие");
      return;
    }
    if (okMsg) toast(okMsg);
  } catch (e) {
    toast(e.message || "Не удалось выполнить действие");
  }
}
export function renderSettingsView() {
  $("view-title").textContent = "Настройки";
  $("view-count").textContent = "Внешний вид, управление и поведение окна";
  $("grid").replaceChildren();
  $("more").hidden = true;
  $("seg").hidden = true;
  $("view-actions").replaceChildren();
  const rows = $("rows");
  rowsVirtual.clear();
  rows.replaceChildren();
  rows.classList.add("settings-mode");

  const addGroup = (title) => {
    const li = document.createElement("li");
    li.className = "settings-group";
    const h = document.createElement("h2");
    h.className = "settings-heading";
    h.textContent = title;
    const card = document.createElement("div");
    card.className = "settings-card";
    li.append(h, card);
    rows.append(li);
    return card;
  };
  const addRow = (card, title, desc, control) => {
    const div = document.createElement("div");
    div.className = "setting-row";
    const info = document.createElement("div");
    info.className = "setting-info";
    const b = document.createElement("b");
    b.textContent = title;
    info.append(b);
    if (desc) {
      const sp = document.createElement("span");
      sp.textContent = desc;
      info.append(sp);
    }
    div.append(info);
    if (control) {
      const ctl = document.createElement("div");
      ctl.className = "setting-control";
      if (Array.isArray(control)) ctl.append(...control);
      else ctl.append(control);
      div.append(ctl);
    }
    card.append(div);
  };
  const addNote = (card, text, cls) => {
    const n = document.createElement("div");
    n.className = `settings-note${cls ? ` ${cls}` : ""}`;
    n.textContent = text;
    card.append(n);
  };
  const segmented = (label, key, options) => {
    const wrap = document.createElement("div");
    wrap.className = "seg ctl";
    wrap.setAttribute("role", "group");
    wrap.setAttribute("aria-label", label);
    for (const opt of options) {
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = opt.name;
      b.dataset.pref = key;
      b.dataset.value = opt.id;
      b.setAttribute("aria-pressed", prefs[key] === opt.id ? "true" : "false");
      b.onclick = () => setPref(key, opt.id);
      wrap.append(b);
    }
    return wrap;
  };
  const optionsGrid = (group, options) => {
    const wrap = document.createElement("div");
    wrap.className = "ov-opts";
    for (const opt of options) wrap.append(overlayOptionButton(group, opt));
    return wrap;
  };

  /* ---- Внешний вид ---- */
  const look = addGroup("Внешний вид");
  addRow(look, "Тема", "Следовать системной или выбрать вручную.", segmented("Тема", "theme", THEMES));
  const swatches = document.createElement("div");
  swatches.className = "swatches";
  swatches.setAttribute("role", "group");
  swatches.setAttribute("aria-label", "Акцент");
  const addSwatch = (id, name, background) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = `swatch${id === "auto" ? " swatch-auto" : ""}`;
    b.dataset.pref = "accent";
    b.dataset.value = id;
    b.setAttribute("aria-pressed", prefs.accent === id ? "true" : "false");
    b.setAttribute("aria-label", `Акцент: ${name}`);
    b.title = name;
    if (background) b.style.background = background;
    b.onclick = () => setPref("accent", id);
    swatches.append(b);
  };
  addSwatch("auto", "Из обложки", null);
  for (const p of ACCENT_PRESETS) {
    addSwatch(p.id, p.name, `linear-gradient(135deg, ${p.light}, ${p.dark})`);
  }
  addRow(
    look,
    "Акцент",
    "«Из обложки» берёт оттенок текущей обложки и откатывается на синий, если цвета не хватает.",
    swatches,
  );
  const scaleWrap = document.createElement("div");
  scaleWrap.style.display = "flex";
  scaleWrap.style.alignItems = "center";
  scaleWrap.style.gap = "8px";
  const scale = document.createElement("input");
  scale.type = "range";
  scale.min = "90";
  scale.max = "120";
  scale.step = "5";
  scale.value = String(prefs.textScale);
  scale.id = "pref-scale";
  scale.dataset.prefRange = "textScale";
  scale.setAttribute("aria-label", "Масштаб текста");
  scale.setAttribute("aria-valuetext", `${prefs.textScale}%`);
  const scaleOut = document.createElement("span");
  scaleOut.className = "pref-value";
  scaleOut.textContent = `${prefs.textScale}%`;
  scale.addEventListener("input", () => {
    const v = +scale.value;
    setPref("textScale", v);
    scaleOut.textContent = `${v}%`;
    scale.setAttribute("aria-valuetext", `${v}%`);
  });
  scaleWrap.append(scale, scaleOut);
  addRow(look, "Масштаб текста", "От 90 до 120% - для мелких экранов и чтения с дивана.", scaleWrap);
  const compactBtn = document.createElement("button");
  compactBtn.type = "button";
  compactBtn.className = "switch";
  compactBtn.dataset.prefToggle = "compact";
  compactBtn.setAttribute("role", "switch");
  compactBtn.setAttribute("aria-checked", prefs.compact ? "true" : "false");
  compactBtn.setAttribute("aria-label", "Компактный режим");
  compactBtn.onclick = () => setPref("compact", !prefs.compact);
  addRow(
    look,
    "Компактный режим",
    "Плотнее строки, меньше отступы и обложки - на экране помещается больше треков.",
    compactBtn,
  );
  addRow(
    look,
    "Раскладка плеера",
    "Как выглядит развёрнутый плеер (клавиша F).",
    optionsGrid("layout", OVERLAY_LAYOUTS),
  );
  addRow(look, "Фон плеера", "Фон развёрнутого плеера; «Эмбиент» следует за обложкой.", optionsGrid("bg", OVERLAY_BGS));

  /* ---- Управление ---- */
  const ctrl = addGroup("Управление");
  const helpBtn = document.createElement("button");
  helpBtn.type = "button";
  helpBtn.className = "btn ghost";
  helpBtn.textContent = "Горячие клавиши…";
  helpBtn.onclick = openHelp;
  addRow(
    ctrl,
    "Горячие клавиши",
    "Space - пауза, F - плеер, Q - очередь, M - звук, L - избранное, ? - полный список.",
    helpBtn,
  );
  const onboardBtn = document.createElement("button");
  onboardBtn.type = "button";
  onboardBtn.className = "btn ghost";
  onboardBtn.textContent = "Пройти обучение";
  onboardBtn.onclick = () => openOnboarding(true);
  addRow(
    ctrl,
    "Знакомство с плеером",
    "Короткая экскурсия по медиатеке, очереди, развёрнутому плееру и настройкам.",
    onboardBtn,
  );

  /* ---- Окно и система ---- */
  const api = settingsApi();
  const available = !!api && shellSettings.available;
  const disabled = !available || settingsBusy;
  const sys = addGroup("Окно и система");
  if (!api && !shellSettings.available) {
    addNote(sys, "Настройки окна доступны только в настольном приложении HiByPlayer для Windows.", "settings-warn");
  } else if (!settingsLoaded) {
    addNote(sys, "Загрузка настроек…");
  }
  const addSwitch = (card, key, title, desc) => {
    const sw = document.createElement("button");
    sw.type = "button";
    sw.className = "switch";
    sw.dataset.setting = key;
    sw.setAttribute("role", "switch");
    sw.setAttribute("aria-checked", shellSettings[key] ? "true" : "false");
    sw.setAttribute("aria-label", title);
    sw.disabled = disabled;
    sw.onclick = () => toggleShellSetting(key, !shellSettings[key]);
    addRow(card, title, desc, sw);
  };
  addSwitch(
    sys,
    "tray",
    "Сворачивать в трей",
    "Кнопка закрытия окна скрывает HiByPlayer в системный трей; музыка продолжает играть.",
  );
  addSwitch(sys, "autostart", "Автозапуск", "Запускать HiByPlayer при входе в Windows свёрнутым в трей.");

  /* ---- Журнал ---- */
  const logs = addGroup("Журнал и диагностика");
  const actions = document.createElement("div");
  actions.className = "settings-actions";
  const actionBtn = (label, name, okMsg, ghost) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = `btn${ghost ? " ghost" : ""}`;
    b.textContent = label;
    b.disabled = !available;
    b.onclick = () => runShellCommand(name, okMsg);
    return b;
  };
  actions.append(
    actionBtn("Открыть лог", "open_log"),
    actionBtn("Папка с логом", "open_log_folder", null, true),
    actionBtn("Очистить лог", "clear_log", "Лог очищен", true),
  );
  logs.append(actions);
  const note = document.createElement("div");
  note.className = "settings-note";
  note.append("Лог ошибок: ");
  const code = document.createElement("code");
  code.textContent = shellSettings.log_path || "app.log в папке данных HiByPlayer";
  note.append(code);
  logs.append(note);
}

export function isSettingsLoaded() {
  return settingsLoaded;
}
export function resetSettingsLoaded() {
  settingsLoaded = false;
}
