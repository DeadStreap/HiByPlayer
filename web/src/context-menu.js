import { isFavourite, toggleFavouriteUuid } from "./favorites.js";
import { syncTitlebarContrast } from "./overlay.js";
import { play } from "./player.js";
import { queueAdd } from "./queue.js";
import { closeSearch } from "./search.js";
import { closeSidebar } from "./sidebar.js";

/* контекстное меню */
let ctxEl = null,
  ctxReturnFocus = null;
function ctxMenuItems(menu) {
  return Array.from(menu.querySelectorAll('button[role="menuitem"]:not([disabled])'));
}
export function closeContextMenu(restoreFocus) {
  if (!ctxEl) return;
  const menu = ctxEl,
    back = ctxReturnFocus;
  ctxEl = null;
  ctxReturnFocus = null;
  menu.remove();
  if (restoreFocus && back?.isConnected && typeof back.focus === "function") back.focus({ preventScroll: true });
}
export function showContextMenu(x, y, entries, opener) {
  closeContextMenu(false);
  const menu = document.createElement("div");
  menu.className = "ctxmenu";
  menu.setAttribute("role", "menu");
  menu.setAttribute("aria-label", "Действия");
  for (const entry of entries || []) {
    if (entry.sep) {
      const sep = document.createElement("div");
      sep.className = "ctx-sep";
      sep.setAttribute("role", "separator");
      menu.append(sep);
      continue;
    }
    const b = document.createElement("button");
    b.type = "button";
    b.setAttribute("role", "menuitem");
    b.tabIndex = -1;
    if (entry.danger) b.className = "danger";
    if (entry.disabled) b.disabled = true;
    b.textContent = entry.label;
    b.onclick = (e) => {
      e.stopPropagation();
      closeContextMenu(true);
      entry.action();
    };
    menu.append(b);
  }
  if (!menu.querySelector('[role="menuitem"]')) return;
  const anchor = opener || document.activeElement;
  if (!(x > 0 || y > 0) && anchor && typeof anchor.getBoundingClientRect === "function") {
    const r = anchor.getBoundingClientRect(); // меню с клавиатуры (Shift+F10)
    x = r.left;
    y = r.bottom + 4;
  }
  menu.addEventListener("keydown", (e) => {
    const items = ctxMenuItems(menu);
    const idx = items.indexOf(document.activeElement);
    const key = e.key;
    if (key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      closeContextMenu(true);
    } else if (key === "ArrowDown" || key === "ArrowUp" || key === "Home" || key === "End") {
      e.preventDefault();
      e.stopPropagation();
      if (!items.length) return;
      let next;
      if (key === "Home") next = 0;
      else if (key === "End") next = items.length - 1;
      else if (key === "ArrowDown") next = (idx + 1 + items.length) % items.length;
      else next = (idx - 1 + items.length) % items.length;
      items[next].focus();
    } else if (key === "Tab") {
      closeContextMenu(false); // отдаём Tab обычной навигации
    }
  });
  document.body.append(menu);
  const box = menu.getBoundingClientRect();
  menu.style.left = `${Math.max(6, Math.min(x, innerWidth - box.width - 8))}px`;
  menu.style.top = `${Math.max(6, Math.min(y, innerHeight - box.height - 8))}px`;
  ctxEl = menu;
  ctxReturnFocus = anchor && anchor !== menu ? anchor : null;
  const items = ctxMenuItems(menu);
  if (items.length) items[0].focus({ preventScroll: true });
}
document.addEventListener("pointerdown", (e) => {
  if (ctxEl && !ctxEl.contains(e.target)) closeContextMenu(false);
});
window.addEventListener("resize", () => {
  closeContextMenu(false);
  syncTitlebarContrast();
  if (innerWidth > 920) closeSidebar(false);
});
document.addEventListener("scroll", () => closeContextMenu(false), true);
function trackQueueItem(body) {
  return {
    uri: body.uri || "",
    uuid: body.uuid || body.track || "",
    dir: body.dir || "",
    file: body.file || "",
    track: body.track || "",
    name: body.name || "",
    artist: body.artist || "",
    album: body.album || "",
  };
}
export function showTrackMenu(e, body, opts) {
  e.preventDefault();
  e.stopPropagation();
  const item = trackQueueItem(body);
  const entries = [
    {
      label: "Играть",
      action: () => {
        if (opts?.closeSearch && typeof closeSearch === "function") closeSearch(true);
        play(body);
      },
    },
    { sep: true },
    { label: "Играть следующим", action: () => queueAdd([item], "next") },
    { label: "В конец очереди", action: () => queueAdd([item], "end") },
  ];
  if (body.uuid && !body.track) {
    entries.push({ sep: true });
    entries.push({
      label: isFavourite(body.uuid) ? "Убрать из избранного" : "В избранное",
      action: () => toggleFavouriteUuid(body.uuid),
    });
  }
  showContextMenu(e.clientX, e.clientY, entries, e.currentTarget || document.activeElement);
}

export function isContextMenuOpen() {
  return !!ctxEl;
}
