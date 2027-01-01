import { api } from "./api.js";
import { $ } from "./dom.js";
import { loadFavourites } from "./favorites.js";
import { recordNavHistory, rollbackOverlayHistory, saveCurrentNavScroll } from "./navigation.js";
import { closeOverlayPops, isOverlayPopOpen, syncOverlayAnimation } from "./overlay-menu.js";
import { store } from "./state.js";
import { toast } from "./toast.js";

/* ---- полноэкранный плеер ---- */
let overlayReturnFocus = null;
/* Кнопки окна поверх тёмного фона плеера становятся светлыми; панель очереди
   перекрывает их и возвращает обычные цвета темы. */
export function syncTitlebarContrast() {
  const ov = $("overlay"),
    qp = $("qpanel");
  const darkOverlay = !!ov && !ov.hidden && (ov.dataset.bg === "cover" || ov.dataset.bg === "dark");
  const panelOpen = !!qp && !qp.hidden;
  document.body.classList.toggle("chrome-on-dark", darkOverlay && !panelOpen);
  /* Навигация слева может остаться над тёмным фоном плеера, даже когда панель
     очереди уже перекрыла кнопки окна справа. */
  let navDark = darkOverlay;
  if (navDark && panelOpen) {
    const nav = $("tb-nav");
    if (nav) {
      const nr = nav.getBoundingClientRect(),
        pr = qp.getBoundingClientRect();
      navDark = pr.width === 0 || nr.right <= pr.left + 0.5;
    }
  }
  document.body.classList.toggle("nav-on-dark", navDark);
}
const OVERLAY_FOCUSABLE = 'button:not([disabled]), input:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])';
function overlayFocusables() {
  const ov = $("overlay");
  return Array.from(ov.querySelectorAll(OVERLAY_FOCUSABLE)).filter(
    (el) => !el.hidden && el.getClientRects().length > 0,
  );
}
export function setOverlay(open, opts) {
  const ov = $("overlay");
  if (open === !ov.hidden) return;
  const silent = !!opts?.silent;
  if (open) {
    overlayReturnFocus =
      document.activeElement && document.activeElement !== document.body ? document.activeElement : null;
    ov.hidden = false;
    ov.setAttribute("aria-hidden", "false");
    document.body.classList.add("overlay-open");
    syncOverlayAnimation();
    const first = $("btn-close");
    if (first) first.focus({ preventScroll: true });
  } else {
    closeOverlayPops();
    ov.hidden = true;
    ov.setAttribute("aria-hidden", "true");
    document.body.classList.remove("overlay-open");
    const back = overlayReturnFocus;
    overlayReturnFocus = null;
    if (back?.isConnected && typeof back.focus === "function") back.focus({ preventScroll: true });
  }
  syncTitlebarContrast();
  if (!silent) {
    if (open) {
      saveCurrentNavScroll();
      recordNavHistory();
    } else rollbackOverlayHistory();
  }
}
export function trapOverlayFocus(e) {
  const ov = $("overlay");
  if (ov.hidden) return;
  const items = overlayFocusables();
  if (!items.length) {
    e.preventDefault();
    return;
  }
  const first = items[0],
    last = items[items.length - 1];
  const active = document.activeElement;
  if (e.shiftKey) {
    if (active === first || !ov.contains(active)) {
      e.preventDefault();
      last.focus();
    }
  } else if (active === last || !ov.contains(active)) {
    e.preventDefault();
    first.focus();
  }
}
export function openOverlay() {
  setOverlay(true);
  loadFavourites();
}
export function toggleOverlay() {
  if ($("overlay").hidden) openOverlay();
  else setOverlay(false);
}
$("btn-expand").onclick = openOverlay;
$("np-cover").onclick = openOverlay;
$("np-titles").onclick = openOverlay;
$("np-titles").addEventListener("keydown", (e) => {
  if (e.key === "Enter" || e.key === " ") {
    if (e.target !== e.currentTarget) return;
    e.preventDefault();
    openOverlay();
  }
});
$("btn-close").onclick = () => setOverlay(false);
/* ---- обновление обложки с плеера по клику в развёрнутом плеере ---- */
let playCoverBusy = false,
  playCoverAt = 0;
async function refreshPlayCover() {
  if (!store.state.connected || !store.state.uuid || store.state.play_state !== 1) return;
  if (playCoverBusy || Date.now() - playCoverAt < 1200) return; // без спама
  playCoverBusy = true;
  const btn = $("ov-cover");
  const before = store.state.cover_version;
  const uuid = store.state.uuid;
  btn.classList.add("busy");
  btn.setAttribute("aria-busy", "true");
  toast("Запрашиваю обложку с плеера…");
  try {
    const r = await api("/api/control", { cmd: "refresh" });
    if (store.state.uuid !== uuid) return; // трек успел смениться
    if (!r.ok) {
      toast("Не удалось обновить обложку");
      return;
    }
    if (r.updated && store.state.cover_version !== before) {
      toast("Обложка обновлена");
      return;
    }
    /* Сервер ставит запрос в фон (pending): ждём снимок состояния по SSE
       с новой cover_version, чтобы не хвалиться раньше перерисовки. */
    const until = Date.now() + 6000;
    while (store.state.uuid === uuid && store.state.cover_version === before && Date.now() < until) {
      await new Promise((res) => setTimeout(res, 50));
    }
    if (store.state.uuid !== uuid) return;
    if (store.state.cover_version !== before) toast("Обложка обновлена");
    else if (r.updated) toast("Обложка получена с плеера");
    else toast("Плеер не прислал новую обложку");
  } catch (e) {
    toast(e.message || "Не удалось обновить обложку");
  } finally {
    playCoverBusy = false;
    playCoverAt = Date.now();
    btn.classList.remove("busy");
    btn.removeAttribute("aria-busy");
  }
}
$("ov-cover").onclick = refreshPlayCover;
$("overlay").addEventListener("click", (e) => {
  if (e.target !== $("overlay")) return;
  if (isOverlayPopOpen()) closeOverlayPops();
});
