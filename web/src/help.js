import { $ } from "./dom.js";
import { closeOverlayPops } from "./overlay-menu.js";

/** @type {Array<[string[], string]>} */
const HELP_ROWS = [
  [["Space"], "Играть / пауза"],
  [["Ctrl", "P"], "Играть / пауза"],
  [["←", "→"], "Перемотка на 10 секунд"],
  [["↑", "↓"], "Громкость на 2%"],
  [["Shift", "←", "→"], "Предыдущий / следующий трек"],
  [["[", "]"], "Предыдущий / следующий трек"],
  [["Ctrl", "←", "→"], "Предыдущий / следующий трек"],
  [["M"], "Выключить / включить звук"],
  [["L"], "Нравится / убрать из избранного"],
  [["S"], "Перемешивание"],
  [["R"], "Режим повтора"],
  [["F"], "Развернуть / свернуть плеер"],
  [["Q"], "Панель очереди"],
  [["Esc"], "Закрыть поиск, плеер, панель или меню"],
  [["Ctrl", "F"], "Поиск по медиатеке"],
  [["Ctrl", ","], "Настройки"],
  [["Alt", "←"], "Назад по истории"],
  [["Alt", "→"], "Вперёд по истории"],
  [["?"], "Эта подсказка"],
];
export function initHelp() {
  const list = $("help-list");
  if (list && !list.childElementCount) {
    for (const [keys, desc] of HELP_ROWS) {
      const row = document.createElement("div");
      row.className = "help-row";
      const dt = document.createElement("dt");
      keys.forEach((k, idx) => {
        if (idx) dt.append("+");
        const kbd = document.createElement("kbd");
        kbd.textContent = k;
        dt.append(kbd);
      });
      const dd = document.createElement("dd");
      dd.textContent = desc;
      row.append(dt, dd);
      list.append(row);
    }
  }
  const dlg = $("help-dialog");
  if (!dlg) return;
  $("help-close").onclick = closeHelp;
  dlg.addEventListener("click", (e) => {
    if (e.target === dlg) closeHelp();
  });
}
export function helpDialogOpen() {
  const dlg = $("help-dialog");
  return !!(dlg && (dlg.open || dlg.hasAttribute("open")));
}
export function openHelp() {
  const dlg = $("help-dialog");
  if (!dlg || helpDialogOpen()) return;
  closeOverlayPops();
  if (typeof dlg.showModal === "function") {
    try {
      dlg.showModal();
      return;
    } catch {
      /* fallback ниже */
    }
  }
  dlg.setAttribute("open", "");
  const btn = $("help-close");
  if (btn) btn.focus({ preventScroll: true });
}
export function closeHelp() {
  const dlg = $("help-dialog");
  if (!dlg) return;
  if (typeof dlg.close === "function" && dlg.open) {
    dlg.close();
    return;
  }
  dlg.removeAttribute("open");
}
