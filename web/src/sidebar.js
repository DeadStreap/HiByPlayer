import { $ } from "./dom.js";

/* ======================================================= мобильное меню */
export function openSidebar(focusEl) {
  const sb = $("sidebar");
  if (!sb.classList.contains("open")) {
    sb.classList.add("open");
    $("backdrop").classList.add("show");
    document.body.classList.add("sidebar-open");
    $("btn-menu").setAttribute("aria-expanded", "true");
    $("btn-menu").setAttribute("aria-label", "Закрыть меню");
  }
  if (focusEl && typeof focusEl.focus === "function") focusEl.focus({ preventScroll: true });
}
export function closeSidebar(restoreFocus) {
  const sb = $("sidebar");
  if (!sb.classList.contains("open")) return;
  sb.classList.remove("open");
  $("backdrop").classList.remove("show");
  document.body.classList.remove("sidebar-open");
  $("btn-menu").setAttribute("aria-expanded", "false");
  $("btn-menu").setAttribute("aria-label", "Меню");
  if (restoreFocus) $("btn-menu").focus({ preventScroll: true });
}
$("btn-menu").onclick = () => {
  if ($("sidebar").classList.contains("open")) {
    closeSidebar(false);
    return;
  }
  openSidebar($("nav").querySelector("button"));
};
$("backdrop").onclick = () => closeSidebar(false);
