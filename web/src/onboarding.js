import { $ } from "./dom.js";
import { helpDialogOpen } from "./help.js";
import { closeOverlayPops } from "./overlay-menu.js";
import { prefs } from "./prefs.js";
import { setPref } from "./ui-prefs.js";

const ONBOARD_STEPS = [
  {
    icon: "i-list",
    kicker: "Шаг 1 из 4",
    title: "Вся музыка в одном окне",
    text: "HiByPlayer показывает медиатеку плеера: песни, альбомы, артистов, жанры, папки и избранное.",
    points: [
      "Найдите нужный раздел в левом меню, а на узком экране - в кнопке «Меню».",
      "Долгие списки прокручиваются плавно: рисуется только видимое окно строк.",
      "Поиск по медиатеке открывается клавишами Ctrl+F, а ? показывает все горячие клавиши.",
    ],
  },
  {
    icon: "i-next-play",
    kicker: "Шаг 2 из 4",
    title: "Очередь и что играет дальше",
    text: "Правый клик по треку, альбому или папке добавляет музыку в очередь.",
    points: [
      "«Играть следующим» поставит выбранное сразу после текущего трека.",
      "Кнопка со списком в нижней панели или клавиша Q открывает панель очереди.",
      "Порядок можно менять перетаскиванием или стрелками, а удаление и «Очистить следующие» легко отменить.",
    ],
  },
  {
    icon: "i-expand",
    kicker: "Шаг 3 из 4",
    title: "Развёрнутый плеер и оформление",
    text: "Клавиша F открывает полноэкранный плеер с крупной обложкой и акцентом из неё.",
    points: [
      "В правом верхнем углу плеера - меню с раскладками и фоном.",
      "Колесо мыши меняет громкость, а свайпы влево и вправо переключают треки.",
      "Пробел - пауза, стрелки - перемотка и громкость, Shift+стрелки - переключение треков.",
    ],
  },
  {
    icon: "i-settings",
    kicker: "Шаг 4 из 4",
    title: "Настройки и память плеера",
    text: "HiByPlayer запоминает ваш выбор и подстраивается под привычки.",
    points: [
      "Тема, акцент, масштаб текста, раскладка и фон плеера применяются сразу и сохраняются.",
      "Очередь, избранное и настройки остаются на месте после перезапуска.",
      "Пройти обучение заново или открыть подсказку можно из настроек в любой момент.",
    ],
  },
];
let onboardIndex = 0;
export function onboardingDialogOpen() {
  const d = $("onboarding-dialog");
  return !!(d && (d.open || d.hasAttribute("open")));
}
function renderOnboarding() {
  const step = ONBOARD_STEPS[onboardIndex];
  if (!step) return;
  $("onboard-kicker").textContent = step.kicker;
  $("onboarding-title").textContent = step.title;
  $("onboard-text").textContent = step.text;
  const art = $("onboard-art");
  art.replaceChildren();
  const svgNS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(svgNS, "svg");
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS(svgNS, "use");
  use.setAttribute("href", `#${step.icon}`);
  svg.append(use);
  art.append(svg);
  const points = $("onboard-points");
  points.replaceChildren();
  for (const line of step.points) {
    const li = document.createElement("li");
    li.textContent = line;
    points.append(li);
  }
  const dots = $("onboard-dots");
  dots.replaceChildren();
  ONBOARD_STEPS.forEach((_, i) => {
    const dot = document.createElement("i");
    if (i === onboardIndex) dot.className = "on";
    dots.append(dot);
  });
  const last = onboardIndex >= ONBOARD_STEPS.length - 1;
  $("onboard-next").textContent = last ? "Готово" : "Далее";
  $("onboard-skip").classList.toggle("show", !last);
}
export function openOnboarding(manual) {
  const dlg = $("onboarding-dialog");
  if (!dlg) return;
  onboardIndex = 0;
  closeOverlayPops();
  renderOnboarding();
  if (typeof dlg.showModal === "function") {
    try {
      dlg.showModal();
      return;
    } catch {
      /* fallback ниже */
    }
  }
  dlg.setAttribute("open", "");
  $("onboard-next").focus({ preventScroll: true });
  void manual;
}
export function closeOnboarding() {
  const dlg = $("onboarding-dialog");
  if (dlg) {
    if (typeof dlg.close === "function" && dlg.open) dlg.close();
    else dlg.removeAttribute("open");
  }
  if (!prefs.onboarded) setPref("onboarded", true);
}
export function onboardNext() {
  if (onboardIndex >= ONBOARD_STEPS.length - 1) {
    closeOnboarding();
    return;
  }
  onboardIndex++;
  renderOnboarding();
}
export function onboardPrev() {
  if (onboardIndex <= 0) return;
  onboardIndex--;
  renderOnboarding();
}
export function maybeShowOnboarding() {
  if (prefs.onboarded || onboardingDialogOpen() || helpDialogOpen()) return;
  if (!$("overlay").hidden) return;
  openOnboarding(false);
}
$("onboard-next").onclick = onboardNext;
$("onboard-skip").onclick = closeOnboarding;
$("onboard-close").onclick = closeOnboarding;
$("onboarding-dialog").addEventListener("click", (e) => {
  if (e.target === $("onboarding-dialog")) closeOnboarding();
});
$("onboarding-dialog").addEventListener("cancel", (e) => {
  e.preventDefault();
  closeOnboarding();
});
