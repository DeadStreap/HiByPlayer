import { api, isAbortError } from "./api.js";
import {
  albumCover,
  artistCover,
  catalog,
  ensureCatalog,
  findCatalogAlbumByName,
  findCatalogArtistByName,
  openCatalogAlbum,
  openCatalogArtist,
} from "./catalog.js";
import { showContextMenu, showTrackMenu } from "./context-menu.js";
import { applyCover, coverApi, searchCoverCache } from "./covers.js";
import { $ } from "./dom.js";
import { artStyle } from "./format.js";
import { leaveForNav, push, setStack } from "./navigation.js";
import { play } from "./player.js";
import { queueAddList } from "./queue.js";
import { SEARCH_SUGGEST_KINDS, searchKindUri, searchListSongsUri, searchSuggestionSub } from "./search-utils.js";
import { closeSidebar } from "./sidebar.js";
import { store } from "./state.js";

/* ======================================================= поиск */
export let searchKind = "songs";
const searchPopInput = $("search-pop-input");
const searchLayer = $("search-layer");
const searchPop = $("search-pop");
const searchList = $("search-list");
const searchStateEl = $("search-state");
const searchClearBtn = $("search-clear");
const SEARCH_SUGGEST_DEBOUNCE = 200;
let searchOpener = null;
let searchTimer = 0;
let activeSearchQuery = "";
const searchSug = { seq: 0, ctrl: null, items: [], optionEls: [], active: -1, query: "" };

export function searchIsOpen() {
  return !!searchLayer && !searchLayer.hidden;
}
function searchClearOptions() {
  searchSug.items = [];
  searchSug.optionEls = [];
  searchSug.active = -1;
  searchPopInput.removeAttribute("aria-activedescendant");
  searchPopInput.setAttribute("aria-expanded", "false");
  searchList.replaceChildren();
  searchList.hidden = true;
}
function searchShowState(text, isError) {
  searchAbortPending();
  searchClearOptions();
  searchStateEl.className = `search-state${isError ? " error" : ""}`;
  searchStateEl.textContent = text || "";
  searchStateEl.hidden = !text;
}
function searchAbortPending() {
  clearTimeout(searchTimer);
  searchTimer = 0;
  searchSug.seq += 1;
  if (searchSug.ctrl) {
    try {
      searchSug.ctrl.abort();
    } catch {
      /* уже отменён */
    }
    searchSug.ctrl = null;
  }
}
export function searchListFirstCover(uri) {
  if (!uri) return Promise.resolve(null);
  let p = searchCoverCache.get(uri);
  if (!p) {
    const qs = new URLSearchParams({ uri: String(uri), start: "0", count: "1" });
    p = api(`/api/list?${qs}`, undefined, 15000)
      .then((r) => {
        const it = r && Array.isArray(r.items) ? r.items[0] : null;
        return it?.name ? { song: it.name, artist: it.artist || "" } : null;
      })
      .catch(() => null);
    if (searchCoverCache.size >= 200) searchCoverCache.clear();
    searchCoverCache.set(uri, p);
  }
  return p;
}
function searchSuggestionCover(item) {
  if (!item) return Promise.resolve(null);
  if (item.type === "song") {
    return Promise.resolve(item.name ? { song: item.name, artist: item.artist || "" } : null);
  }
  if (item.type === "album") {
    const album = catalog ? findCatalogAlbumByName(item.name) : null;
    return Promise.resolve((album && albumCover(album)) || { album: item.name });
  }
  if (item.type === "artist") {
    const artist = catalog ? findCatalogArtistByName(item.name) : null;
    const cover = artist && artistCover(artist);
    if (cover) return Promise.resolve(cover);
  }
  return searchListFirstCover(searchListSongsUri(item.type, item.name));
}
export function attachCoverImg(el, cover) {
  if (!el || !cover) return;
  const url = coverApi(cover);
  if (!url) return;
  const img = document.createElement("img");
  img.alt = "";
  img.dataset.src = url;
  el.prepend(img);
  applyCover(img);
}
function attachSearchSuggestionCover(art, item) {
  searchSuggestionCover(item).then((cover) => {
    if (cover && art.isConnected) attachCoverImg(art, cover);
  });
}
function setSearchActive(idx) {
  const items = searchSug.items;
  if (!items.length) {
    searchSug.active = -1;
    searchPopInput.removeAttribute("aria-activedescendant");
    return;
  }
  if (idx < 0) idx = items.length - 1;
  if (idx >= items.length) idx = 0;
  searchSug.active = idx;
  searchSug.optionEls.forEach((el, i) => {
    const on = i === idx;
    el.classList.toggle("active", on);
    el.setAttribute("aria-selected", on ? "true" : "false");
  });
  const el = searchSug.optionEls[idx];
  if (el) {
    searchPopInput.setAttribute("aria-activedescendant", el.id);
    if (typeof el.scrollIntoView === "function") el.scrollIntoView({ block: "nearest" });
  }
}
function renderSearchSuggestions(groups) {
  searchClearOptions();
  const flat = [];
  const frag = document.createDocumentFragment();
  let gid = 0;
  for (const group of groups) {
    if (!group.items.length) continue;
    const wrap = document.createElement("div");
    wrap.className = "search-group";
    wrap.setAttribute("role", "group");
    const label = document.createElement("div");
    label.className = "search-sec-label";
    label.id = `search-sec-${gid++}`;
    label.textContent = group.label;
    wrap.setAttribute("aria-labelledby", label.id);
    wrap.append(label);
    for (const item of group.items) {
      const i = flat.length;
      const opt = document.createElement("button");
      opt.type = "button";
      opt.className = "search-opt";
      opt.id = `search-opt-${i}`;
      opt.tabIndex = -1;
      opt.setAttribute("role", "option");
      opt.setAttribute("aria-selected", "false");
      opt.innerHTML =
        '<span class="search-art" aria-hidden="true"><span class="letter"></span></span>' +
        '<span class="search-opt-body"><b></b><span></span></span>';
      const art = opt.querySelector(".search-art");
      art.setAttribute("style", artStyle(item.name || "♪"));
      art.querySelector(".letter").textContent = (item.name || "♪").trim().charAt(0).toUpperCase() || "♪";
      opt.querySelector(".search-opt-body b").textContent = item.name || "(без названия)";
      opt.querySelector(".search-opt-body span").textContent = searchSuggestionSub(item);
      attachSearchSuggestionCover(art, item);
      opt.onclick = () => activateSearchSuggestion(item);
      opt.oncontextmenu = (e) => showSearchSuggestionMenu(e, item);
      flat.push(item);
      wrap.append(opt);
    }
    frag.append(wrap);
  }
  if (!flat.length) {
    searchShowState("Ничего не найдено");
    return;
  }
  searchStateEl.hidden = true;
  searchStateEl.textContent = "";
  searchSug.items = flat;
  searchSug.optionEls = Array.from(frag.querySelectorAll(".search-opt"));
  searchList.append(frag);
  searchList.hidden = false;
  searchPopInput.setAttribute("aria-expanded", "true");
}
async function fetchSearchSuggestions(q, seq) {
  if (seq !== searchSug.seq || !searchIsOpen()) return;
  const ctrl = new AbortController();
  searchSug.ctrl = ctrl;
  searchSug.query = q;
  const reqs = SEARCH_SUGGEST_KINDS.map((k) => {
    const uri = searchKindUri(k.kind, q);
    const qs = new URLSearchParams({ uri: String(uri), start: "0", count: String(k.count) });
    return api(`/api/list?${qs}`, undefined, 15000, ctrl.signal)
      .then((r) => ({ k, uri, r }))
      .catch((e) => ({ k, uri, error: e }));
  });
  searchPopInput.setAttribute("aria-busy", "true");
  let results;
  try {
    results = await Promise.all(reqs);
  } finally {
    if (searchSug.ctrl === ctrl) searchSug.ctrl = null;
    searchPopInput.removeAttribute("aria-busy");
  }
  if (seq !== searchSug.seq || ctrl.signal.aborted || !searchIsOpen()) return;
  if (results.every((x) => x.error || !x.r || !Array.isArray(x.r.items))) {
    const err = results.map((x) => x.error).find((e) => e && !isAbortError(e));
    searchShowState(err?.message ? err.message : "Не удалось загрузить предложения", true);
    return;
  }
  const groups = [];
  for (const { k, uri, r, error } of results) {
    if (error || !r || !Array.isArray(r.items)) continue;
    const items = r.items
      .slice(0, k.count)
      .map((it) => {
        if (k.kind === "songs") {
          return {
            type: "song",
            uri,
            uuid: it.uuid || "",
            name: it.name || "",
            artist: it.artist || "",
            sampleBits: it.sample_bits || 0,
          };
        }
        return {
          type: k.kind.slice(0, -1),
          uri,
          name: it.name || "",
          uuid: it.uuid || "",
          count: Number(it.data) || 0,
        };
      })
      .filter((it) => it.name);
    if (items.length) groups.push({ label: k.label, items });
  }
  if (searchPopInput.value.trim() !== q) return;
  if (!groups.length) {
    searchAbortPending();
    searchClearOptions();
    searchStateEl.className = "search-state";
    searchStateEl.textContent = `Ничего не найдено по запросу «${q}»`;
    searchStateEl.hidden = false;
    return;
  }
  renderSearchSuggestions(groups);
}
function onSearchPopInput() {
  const q = searchPopInput.value.trim();
  searchClearBtn.hidden = !searchPopInput.value;
  searchAbortPending();
  if (!q) {
    searchSug.query = "";
    searchStateEl.className = "search-state";
    searchClearOptions();
    searchStateEl.textContent = "Начните вводить название, исполнителя, альбом или жанр.";
    searchStateEl.hidden = false;
    return;
  }
  searchSug.query = q;
  searchStateEl.className = "search-state";
  searchClearOptions();
  searchStateEl.textContent = "Ищу…";
  searchStateEl.hidden = false;
  const seq = searchSug.seq;
  searchTimer = setTimeout(() => {
    searchTimer = 0;
    fetchSearchSuggestions(q, seq);
  }, SEARCH_SUGGEST_DEBOUNCE);
}
async function openSearchListSuggestion(item) {
  closeSearch(false);
  leaveForNav();
  const name = item.name;
  if (item.type === "album" || item.type === "artist") {
    let found = null;
    try {
      await ensureCatalog();
    } catch {
      /* откат на обычный список */
    }
    if (item.type === "album") found = findCatalogAlbumByName(name);
    else found = findCatalogArtistByName(name);
    if (found) {
      if (item.type === "album") openCatalogAlbum(found);
      else openCatalogArtist(found);
      return;
    }
  }
  if (item.type === "album") push(`2#1@[05]${name}`, name);
  else if (item.type === "artist") push(`3#0@[03]${name}@[05]`, name);
  else if (item.type === "genre") push(`3#0@[04]${name}@[05]`, name);
}
function activateSearchSuggestion(item) {
  if (!item) return;
  if (item.type === "song") {
    closeSearch(true);
    play({ uri: item.uri, uuid: item.uuid });
  } else {
    openSearchListSuggestion(item);
  }
}
function showSearchSuggestionMenu(e, item) {
  e.preventDefault();
  e.stopPropagation();
  if (item.type === "song") {
    showTrackMenu(
      e,
      { uri: item.uri, uuid: item.uuid, name: item.name, artist: item.artist, album: "" },
      { closeSearch: true },
    );
    return;
  }
  const songsUri = searchListSongsUri(item.type, item.name);
  showContextMenu(
    e.clientX,
    e.clientY,
    [
      {
        label: "Слушать",
        action: () => {
          closeSearch(true);
          play({ uri: songsUri, index: 0 });
        },
      },
      { sep: true },
      { label: "Играть следующим", action: () => queueAddList(songsUri, "next") },
      { label: "В конец очереди", action: () => queueAddList(songsUri, "end") },
    ],
    e.currentTarget || document.activeElement,
  );
}
export function openSearch() {
  if (!store.state.connected) return;
  if (searchIsOpen()) {
    searchPopInput.focus();
    searchPopInput.select();
    return;
  }
  const active = document.activeElement;
  const drawerOpen = $("sidebar").classList.contains("open");
  searchOpener =
    active && active !== document.body && !searchLayer.contains(active) && !(drawerOpen && active.closest?.("#sidebar"))
      ? active
      : drawerOpen
        ? $("btn-menu")
        : null;
  closeSidebar(false);
  searchLayer.hidden = false;
  searchPopInput.focus({ preventScroll: true });
  searchPopInput.select();
  searchClearBtn.hidden = !searchPopInput.value;
  if (searchPopInput.value.trim()) onSearchPopInput();
  else {
    searchAbortPending();
    searchSug.query = "";
    searchClearOptions();
    searchStateEl.className = "search-state";
    searchStateEl.textContent = "Начните вводить название, исполнителя, альбом или жанр.";
    searchStateEl.hidden = false;
  }
}
export function closeSearch(restoreFocus) {
  if (!searchIsOpen()) return;
  searchAbortPending();
  searchLayer.hidden = true;
  searchClearOptions();
  searchPopInput.removeAttribute("aria-busy");
  const back = searchOpener;
  searchOpener = null;
  if (restoreFocus && back?.isConnected && typeof back.focus === "function") back.focus({ preventScroll: true });
}
export function trapSearchFocus(e) {
  const pop = $("search-pop");
  if (!pop) return;
  const items = Array.from(
    pop.querySelectorAll('input:not([disabled]):not([tabindex="-1"]), button:not([disabled]):not([tabindex="-1"])'),
  ).filter((el) => !el.hidden && el.getClientRects().length > 0);
  if (!items.length) {
    e.preventDefault();
    return;
  }
  const first = items[0],
    last = items[items.length - 1],
    active = document.activeElement;
  if (e.shiftKey) {
    if (active === first || !pop.contains(active)) {
      e.preventDefault();
      last.focus();
    }
  } else if (active === last || !pop.contains(active)) {
    e.preventDefault();
    first.focus();
  }
}
function onSearchPopKeydown(e) {
  const key = e.key || "";
  if (key === "ArrowDown" || key === "ArrowUp") {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    e.preventDefault();
    e.stopPropagation();
    if (!searchSug.items.length) return;
    const cur = searchSug.active;
    setSearchActive(key === "ArrowDown" ? cur + 1 : cur - 1);
    return;
  }
  if (key === "Enter") {
    if (e.isComposing) return;
    if (e.target !== searchPopInput) return;
    e.preventDefault();
    e.stopPropagation();
    const item = searchSug.active >= 0 ? searchSug.items[searchSug.active] : null;
    if (item) activateSearchSuggestion(item);
    else runSearch(searchPopInput.value.trim());
    return;
  }
  if (key === "Escape" || e.code === "Escape") {
    e.preventDefault();
    e.stopPropagation();
    closeSearch(true);
    return;
  }
  if ((e.ctrlKey || e.metaKey) && e.code === "KeyF") {
    e.preventDefault();
    searchPopInput.focus({ preventScroll: true });
    searchPopInput.select();
  }
}
function runSearch(query) {
  const q = String(query !== undefined ? query : searchPopInput.value.trim() || activeSearchQuery).trim();
  if (!q) return;
  if (searchPopInput.value.trim() !== q) searchPopInput.value = q;
  activeSearchQuery = q;
  closeSearch(false);
  leaveForNav();
  closeSidebar(false);
  for (const b of $("nav").children) if (b.dataset.nav) b.setAttribute("aria-current", "false");
  $("seg").hidden = false;
  for (const b of $("seg").children) b.setAttribute("aria-pressed", b.dataset.kind === searchKind);
  setStack([]);
  push(
    "3#" +
      (searchKind === "songs" ? "1" : "0") +
      "@[07]" +
      q +
      { songs: "@[01]", albums: "@[05]", artists: "@[03]", genres: "@[04]" }[searchKind],
    `«${q}»`,
  );
}
searchPopInput.addEventListener("input", onSearchPopInput);
searchPop.addEventListener("keydown", onSearchPopKeydown);
searchLayer.addEventListener("click", (e) => {
  if (e.target === searchLayer) closeSearch(true);
});
searchClearBtn.onclick = () => {
  searchPopInput.value = "";
  searchPopInput.focus({ preventScroll: true });
  onSearchPopInput();
};
$("search-open").onclick = () => {
  focusSearchInput();
};
$("seg").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  searchKind = b.dataset.kind;
  runSearch(activeSearchQuery);
});
export function focusSearchInput() {
  openSearch();
}

export function getActiveSearchQuery() {
  return activeSearchQuery;
}
export function restoreSearchQuery(value) {
  activeSearchQuery = value || "";
  searchPopInput.value = activeSearchQuery;
}
export function setSearchKind(kind) {
  searchKind = kind;
}
