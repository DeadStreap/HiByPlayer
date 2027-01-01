import { api, isAbortError } from "./api.js";
import { catalogRoot, ensureCatalog } from "./catalog.js";
import { HOME_VIEW, NAV, navIndexOf, PAGE, QUEUE_VIEW, SETTINGS_VIEW } from "./constants.js";
import { closeContextMenu, isContextMenuOpen } from "./context-menu.js";
import { resetCoverPrefetch } from "./covers.js";
import { $ } from "./dom.js";
import { cancelHomeRefresh, loadHome } from "./home.js";
import { rowsVirtual } from "./lists.js";
import { setOverlay } from "./overlay.js";
import { closeQueuePanel, queuePanelIsOpen, refreshQueue, renderQueueView, updateQueueNav } from "./queue.js";
import {
  closeSearch,
  focusSearchInput,
  getActiveSearchQuery,
  restoreSearchQuery,
  searchIsOpen,
  searchKind,
  setSearchKind,
} from "./search.js";
import { isSettingsLoaded, loadShellSettings, renderSettingsView, resetSettingsLoaded } from "./settings.js";
import { closeSidebar } from "./sidebar.js";
import { store } from "./state.js";
import { renderView } from "./views.js";

/* ---- состояние навигации ---- */
export let stack = []; // навигация по медиатеке
export let activeNav = navIndexOf(HOME_VIEW);
let navHistory = []; // история экранов для кнопок «назад/вперёд»
let navHistoryPos = -1;
let navRestoring = false;
const NAV_HISTORY_MAX = 60;

export function setStack(next) {
  stack = next;
}
export function setActiveNav(i) {
  activeNav = i;
  for (const b of $("nav").children) if (b.dataset.nav) b.setAttribute("aria-current", +b.dataset.nav === i);
}
export function canNavBack() {
  return navHistoryPos > 0;
}
export function canNavForward() {
  return navHistoryPos < navHistory.length - 1;
}

export function openSettingsView() {
  if (!store.state.connected) return;
  const idx = NAV.findIndex((n) => n[1] === SETTINGS_VIEW);
  if (idx < 0) return;
  closeSidebar(false);
  openNav(idx);
}
export function buildNav() {
  const nav = $("nav");
  nav.replaceChildren();
  NAV.forEach(([name, uri, icon], i) => {
    if (!uri) {
      const label = document.createElement("div");
      label.className = "nav-label";
      label.textContent = name;
      nav.append(label);
      return;
    }
    const b = document.createElement("button");
    b.className = "item";
    b.innerHTML = `<svg aria-hidden="true"><use href="#${icon}"/></svg><span></span>`;
    b.children[1].textContent = name;
    b.dataset.uri = uri;
    b.dataset.nav = String(i);
    b.onclick = () => {
      openNav(i);
      closeSidebar();
    };
    nav.append(b);
  });
  updateQueueNav();
}
let viewLoadCtrl = null;
function abortViewLoad() {
  if (viewLoadCtrl) {
    try {
      viewLoadCtrl.abort();
    } catch {
      /* уже отменён */
    }
    viewLoadCtrl = null;
  }
}
function scrollContentTop() {
  const sc = document.querySelector(".content");
  if (sc) sc.scrollTop = 0;
}
/* ---- история переходов для кнопок «назад/вперёд» ---- */
function captureNavState() {
  const sc = document.querySelector(".content");
  const onSearch = !$("seg").hidden && stack.length === 1 && !stack[0].view && /@\[07\]/.test(stack[0].uri || "");
  return {
    activeNav,
    segHidden: $("seg").hidden,
    searchKind,
    searchValue: onSearch ? getActiveSearchQuery() : "",
    stack: stack.slice(),
    scrollTop: sc ? sc.scrollTop : 0,
    overlay: !$("overlay").hidden,
  };
}
function navViewKey(st) {
  const views = st.stack
    .map((v) => [v.view || "list", v.uri || "", v.title || "", v.artistKey || "", v.albumKey || ""].join("\u001f"))
    .join("\u001e");
  return [st.activeNav, st.segHidden ? 1 : 0, st.searchKind, st.searchValue, views].join("\u001d");
}
function navStateKey(st) {
  return `${navViewKey(st)}\u001d${st.overlay ? "1" : "0"}`;
}
/* Закрытие плеера крестиком/Esc/F/свайпом возвращает указатель истории на
   предыдущий шаг без плеера: «Вперёд» снова разворачивает плеер. */
export function rollbackOverlayHistory() {
  if (navRestoring || navHistoryPos < 0) return;
  const cur = navHistory[navHistoryPos];
  if (!cur?.overlay) return;
  let p = navHistoryPos - 1;
  while (p >= 0 && navHistory[p].overlay) p--;
  if (p >= 0) {
    navHistoryPos = p;
  } else {
    const st = captureNavState();
    st.key = navStateKey(st);
    navHistory[navHistoryPos] = st;
  }
  updateNavHistoryButtons();
}
export function saveCurrentNavScroll() {
  const entry = navHistory[navHistoryPos];
  if (!entry) return;
  const sc = document.querySelector(".content");
  entry.scrollTop = sc ? sc.scrollTop : 0;
}
export function updateNavHistoryButtons() {
  const online = !!store.state.connected;
  const back = $("tb-back"),
    forward = $("tb-forward");
  if (!back || !forward) return;
  const setDisabled = (btn, flag) => {
    if (btn && btn.disabled !== flag) btn.disabled = flag;
  };
  setDisabled($("tb-home"), !online);
  setDisabled($("tb-search"), !online);
  setDisabled(back, !online || navHistoryPos <= 0);
  setDisabled(forward, !online || navHistoryPos >= navHistory.length - 1);
}
function isSearchNavState(st) {
  return !st.segHidden && st.stack.length === 1 && !st.stack[0].view && /@\[07\]/.test(st.stack[0].uri || "");
}
export function recordNavHistory() {
  if (navRestoring) return;
  const state = captureNavState();
  const key = navStateKey(state);
  state.key = key;
  const prev = navHistoryPos >= 0 ? navHistory[navHistoryPos] : null;
  if (prev && (prev.key === key || (isSearchNavState(prev) && isSearchNavState(state)))) {
    navHistory[navHistoryPos] = state; // уточнение того же запроса не плодит шаги
    navHistory = navHistory.slice(0, navHistoryPos + 1);
  } else {
    navHistory = navHistory.slice(0, navHistoryPos + 1);
    navHistory.push(state);
    if (navHistory.length > NAV_HISTORY_MAX) navHistory.shift();
    navHistoryPos = navHistory.length - 1;
  }
  updateNavHistoryButtons();
}
function restoreNavState(state) {
  const wantOverlay = !!state.overlay;
  const cur = captureNavState();
  if (navViewKey(cur) === navViewKey(state)) {
    /* отличается только полноэкранный плеер - не перерисовываем страницу */
    navRestoring = true;
    if (wantOverlay !== !$("overlay").hidden) setOverlay(wantOverlay, { silent: true });
    navRestoring = false;
    updateNavHistoryButtons();
    return;
  }
  navRestoring = true;
  abortViewLoad();
  if (wantOverlay !== !$("overlay").hidden) setOverlay(wantOverlay, { silent: true });
  activeNav = state.activeNav;
  const segHidden = !!state.segHidden;
  $("seg").hidden = segHidden;
  for (const b of $("nav").children)
    if (b.dataset.nav !== undefined)
      b.setAttribute("aria-current", !segHidden && +b.dataset.nav === activeNav ? "true" : "false");
  setSearchKind(state.searchKind || "songs");
  for (const b of $("seg").children) b.setAttribute("aria-pressed", b.dataset.kind === searchKind ? "true" : "false");
  restoreSearchQuery(state.searchValue || "");
  stack = state.stack.slice();
  const v = stack[stack.length - 1];
  if (!v) {
    navRestoring = false;
    updateNavHistoryButtons();
    return;
  }
  renderView(false);
  const restoreScroll = () => {
    const sc = document.querySelector(".content");
    if (sc && stack[stack.length - 1] === v) sc.scrollTop = state.scrollTop || 0;
  };
  restoreScroll();
  if (v.view === HOME_VIEW) {
    cancelHomeRefresh();
    loadHome();
  } else if (v.view === QUEUE_VIEW) {
    refreshQueue();
  } else if (v.view === SETTINGS_VIEW) {
    renderSettingsView();
    if (!isSettingsLoaded())
      loadShellSettings().then(() => {
        const cur = stack[stack.length - 1];
        if (cur && cur.view === SETTINGS_VIEW) renderSettingsView();
      });
  } else if (v.view) {
    load(false);
  } else if (!v.items || (!v.items.length && v.size == null)) {
    load(true);
  }
  requestAnimationFrame(restoreScroll);
  navRestoring = false;
  updateNavHistoryButtons();
}
export function leaveForNav(keepPos) {
  if (typeof searchIsOpen === "function" && searchIsOpen()) closeSearch(false);
  if (!$("overlay").hidden) {
    setOverlay(false, { silent: true });
    if (!keepPos) rollbackOverlayHistory();
  }
  if (typeof queuePanelIsOpen === "function" && queuePanelIsOpen()) closeQueuePanel(false);
  if (isContextMenuOpen()) closeContextMenu(false);
}
export function navBack() {
  if (!store.state.connected || navHistoryPos <= 0) return;
  saveCurrentNavScroll();
  leaveForNav(true);
  closeSidebar(false);
  navHistoryPos -= 1;
  restoreNavState(navHistory[navHistoryPos]);
}
export function navForward() {
  if (!store.state.connected || navHistoryPos >= navHistory.length - 1) return;
  saveCurrentNavScroll();
  leaveForNav(true);
  closeSidebar(false);
  navHistoryPos += 1;
  restoreNavState(navHistory[navHistoryPos]);
}
export function navHome() {
  if (!store.state.connected) return;
  saveCurrentNavScroll();
  leaveForNav();
  closeSidebar(false);
  const idx = navIndexOf(HOME_VIEW);
  if (idx >= 0) openNav(idx);
}
export function navSearch() {
  if (!store.state.connected) return;
  closeSidebar(false);
  focusSearchInput();
}

export function openNav(i) {
  saveCurrentNavScroll();
  activeNav = i;
  for (const b of $("nav").children) if (b.dataset.nav) b.setAttribute("aria-current", +b.dataset.nav === i);
  const [, uri] = NAV[i];
  $("seg").hidden = true;
  abortViewLoad();
  resetCoverPrefetch();
  if (typeof queuePanelIsOpen === "function" && queuePanelIsOpen()) closeQueuePanel(false);
  stack = [];
  scrollContentTop();
  if (uri === HOME_VIEW) {
    stack = [{ view: HOME_VIEW, title: "Главная" }];
    cancelHomeRefresh();
    renderView(false);
    recordNavHistory();
    loadHome();
    return;
  }
  if (uri === QUEUE_VIEW) {
    stack = [{ view: QUEUE_VIEW, title: "Очередь" }];
    renderView(false);
    recordNavHistory();
    refreshQueue();
    return;
  }
  if (uri === SETTINGS_VIEW) {
    stack = [{ view: SETTINGS_VIEW, title: "Настройки" }];
    resetSettingsLoaded();
    renderView(false);
    recordNavHistory();
    loadShellSettings().then(() => {
      const v = stack[stack.length - 1];
      if (v && v.view === SETTINGS_VIEW) renderSettingsView();
    });
    return;
  }
  if (uri === "1#0@[03]") {
    stack = [catalogRoot("artists")];
    recordNavHistory();
    load(true);
    return;
  }
  if (uri === "1#0@[05]") {
    stack = [catalogRoot("albums")];
    recordNavHistory();
    load(true);
    return;
  }
  push(uri, NAV[i][0]);
}

/* ---- стек навигации ---- */
export function push(uri, title, _keepSeg) {
  saveCurrentNavScroll();
  resetCoverPrefetch();
  if (typeof queuePanelIsOpen === "function" && queuePanelIsOpen()) closeQueuePanel(false);
  stack.push({ uri, title, items: [], size: null });
  scrollContentTop();
  recordNavHistory();
  load(true);
}
export function popTo(n) {
  saveCurrentNavScroll();
  resetCoverPrefetch();
  if (typeof queuePanelIsOpen === "function" && queuePanelIsOpen()) closeQueuePanel(false);
  stack.length = n + 1;
  scrollContentTop();
  recordNavHistory();
  load(true);
}

export async function load(fresh) {
  const v = stack[stack.length - 1];
  if (!v) return;
  if (v.view === HOME_VIEW) {
    // «Главная»: превью истории и избранного
    renderView(false);
    loadHome();
    return;
  }
  if (v.view === QUEUE_VIEW) {
    // очередь хранится в мосте
    renderQueueView();
    return;
  }
  if (v.view === SETTINGS_VIEW) {
    renderSettingsView();
    return;
  }
  if (v.view) {
    // каталог артистов/альбомов
    if (fresh) renderView(true);
    try {
      await ensureCatalog();
    } catch (e) {
      if (stack[stack.length - 1] === v) {
        $("grid").replaceChildren();
        rowsVirtual.set({ items: [], emptyText: e.message });
        $("more").hidden = true;
      }
      return;
    }
    if (stack[stack.length - 1] !== v) return;
    renderView(false);
    return;
  }
  if (fresh) {
    abortViewLoad();
    v.items = [];
    v.size = null;
    renderView(true);
  }
  const qs = new URLSearchParams({ uri: String(v.uri), start: String(v.items.length), count: String(PAGE) });
  if (v.size != null) qs.set("size", v.size);
  $("more").disabled = true;
  const ctrl = new AbortController();
  viewLoadCtrl = ctrl;
  try {
    const r = await api(`/api/list?${qs}`, undefined, 45000, ctrl.signal);
    if (ctrl.signal.aborted || stack[stack.length - 1] !== v) return;
    v.size = r.size;
    v.kind = r.kind;
    v.items.push(...r.items);
    renderView(false);
  } catch (e) {
    if (isAbortError(e) || ctrl.signal.aborted) return;
    if (stack[stack.length - 1] === v) {
      $("grid").replaceChildren();
      rowsVirtual.set({ items: [], emptyText: e.message });
    }
  } finally {
    if (viewLoadCtrl === ctrl) viewLoadCtrl = null;
    $("more").disabled = false;
  }
}
