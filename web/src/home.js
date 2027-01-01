import { api, control } from "./api.js";
import { artistCover, catalog, ensureCatalog } from "./catalog.js";
import { HOME_VIEW } from "./constants.js";
import { applyCover, coverApi } from "./covers.js";
import { $ } from "./dom.js";
import { artStyle, normText, plural } from "./format.js";
import {
  cloneHomeFilter,
  HOME_FILTER_KEY,
  homeFilterActive,
  homeListDesc,
  homePlayErrorForFilter,
  homePlayOkForFilter,
  normHomeFilter,
  reconcileHomeFilter,
} from "./home-model.js";
import { rowsVirtual } from "./lists.js";
import { push, stack } from "./navigation.js";
import { closeOverlayPops } from "./overlay-menu.js";
import { play } from "./player.js";
import { catalogQueueItems, queueApi, queueMode, resyncState } from "./queue.js";
import { store } from "./state.js";
import { toast } from "./toast.js";

/* ======================================================= главная */
const HOME_RECENT_URI = "1#1@[09]";
const HOME_FAV_URI = "1#1@[08]";
const HOME_ALL_URI = "1#1@[01]";
let homeData = null; // превью «Главной»: история, избранное, размер медиатеки
let homeGen = 0,
  homeRefreshTimer = 0,
  homePlayBusy = false;

function activeHome() {
  const v = stack[stack.length - 1];
  return !!(v && v.view === HOME_VIEW);
}
/* ---- настройка подборки: жанр или артисты ---- */
function loadHomeFilter() {
  try {
    return normHomeFilter(JSON.parse(localStorage.getItem(HOME_FILTER_KEY) || "null"));
  } catch {
    return { genre: "", artists: [] };
  }
}
function saveHomeFilter() {
  try {
    localStorage.setItem(HOME_FILTER_KEY, JSON.stringify(homeFilter));
  } catch {
    /* приватный режим */
  }
}
let homeFilter = loadHomeFilter();
const homeTune = { tab: "genre", draft: cloneHomeFilter(homeFilter), loading: false, error: "", token: 0, search: "" };
let homeTuneCatalogSyncing = false;

function homeGenreInfo(name) {
  if (!name || !catalog || !Array.isArray(catalog.genres)) return null;
  const want = normText(name);
  return catalog.genres.find((g) => normText(g.name) === want) || null;
}
function homeArtistTracks() {
  if (!catalog || !Array.isArray(catalog.tracks)) return null;
  const keys = new Set(homeFilter.artists.map((a) => a.key));
  return catalog.tracks.filter((t) => keys.has(t.artist_key));
}
/* Если медиатека изменилась, убираем из сохранённого фильтра то, чего в ней
   больше нет. Пустой список жанров/артистов не считаем доказательством:
   каталог мог собраться без этих данных. */
function reconcileHomeFilterCatalog(data) {
  const res = reconcileHomeFilter(homeFilter, data);
  homeFilter = res.filter;
  if (res.changed) {
    saveHomeFilter();
    homeTune.draft = cloneHomeFilter(homeFilter);
  }
  return res.changed;
}
function ensureHomeFilterCatalog() {
  if (!homeFilterActive()) return;
  if (catalog) {
    if (reconcileHomeFilterCatalog(catalog) && activeHome()) renderHomeData();
    return;
  }
  if (homeTuneCatalogSyncing) return;
  homeTuneCatalogSyncing = true;
  ensureCatalog()
    .then((data) => {
      homeTuneCatalogSyncing = false;
      reconcileHomeFilterCatalog(data);
      if (activeHome()) renderHomeData();
    })
    .catch(() => {
      homeTuneCatalogSyncing = false;
    });
}
function homeHeroInfo() {
  if (homeFilter.genre) {
    const info = homeGenreInfo(homeFilter.genre);
    const n = info && Number.isFinite(info.tracks) ? info.tracks : null;
    const meta =
      n == null
        ? "Подборка по жанру"
        : n === 0
          ? "В жанре нет треков"
          : `${n} ${plural(n, "трек", "трека", "треков")} в жанре`;
    return {
      tracks: n,
      showTail: n !== 0,
      kicker: "Жанр",
      title: homeFilter.genre,
      sub: "Случайная очередь из треков этого жанра в один клик.",
      meta,
      playTitle: `Слушать треки жанра ${homeFilter.genre} вперемешку`,
      playAria: `Включить треки жанра ${homeFilter.genre} вперемешку`,
      filterLabel: `жанр ${homeFilter.genre}`,
    };
  }
  if (homeFilter.artists.length) {
    const tracks = homeArtistTracks();
    const n = tracks ? tracks.length : null;
    const meta =
      n == null
        ? "Подборка по артистам"
        : n === 0
          ? "Нет треков в подборке"
          : `${n} ${plural(n, "трек", "трека", "треков")} в подборке`;
    const names = homeFilter.artists.map((a) => a.name);
    const single = names.length === 1;
    const title = names.length <= 2 ? names.join(" и ") : `${names.slice(0, 2).join(", ")} и ещё ${names.length - 2}`;
    return {
      tracks: n,
      showTail: n !== 0,
      kicker: single ? "Артист" : "Артисты",
      title,
      sub: single
        ? "Случайная очередь из треков этого артиста в один клик."
        : "Случайная очередь из треков выбранных артистов в один клик.",
      meta,
      playTitle: single
        ? `Слушать треки артиста ${names[0]} вперемешку`
        : "Слушать треки выбранных артистов вперемешку",
      playAria: single
        ? `Включить треки артиста ${names[0]} вперемешку`
        : "Включить треки выбранных артистов вперемешку",
      filterLabel: single ? `артист ${names[0]}` : "выбранные артисты",
    };
  }
  const total = homeData && Number.isFinite(homeData.total) ? homeData.total : null;
  const meta =
    total == null
      ? homeData
        ? "Вся медиатека"
        : "Собираю медиатеку…"
      : total > 0
        ? `${total} ${plural(total, "трек", "трека", "треков")} в медиатеке`
        : "Медиатека пуста";
  return {
    tracks: total,
    showTail: true,
    kicker: "Главная",
    title: "Всё вперемешку",
    sub: "Случайная очередь из всех треков медиатеки в один клик.",
    meta,
    playTitle: "Слушать все треки вперемешку",
    playAria: "Включить все треки вперемешку",
    filterLabel: "",
  };
}
function homeShuffleActive() {
  const q = store.state?.queue;
  return !!(q?.owner && q.source === "home" && queueMode(q) === 4);
}
export function renderHomePlayState(info) {
  const btn = $("home-play");
  if (!btn) return;
  const h = info || homeHeroInfo();
  const shuffle = store.state.connected && homeShuffleActive();
  const playing = shuffle && store.state.play_state === 1;
  const use = btn.querySelector("use");
  if (use) use.setAttribute("href", playing ? "#i-pause" : "#i-play");
  btn.classList.toggle("busy", homePlayBusy);
  btn.disabled = homePlayBusy || !store.state.connected || (!shuffle && h.tracks === 0);
  if (shuffle) {
    const label = playing ? "Пауза" : "Играть";
    btn.setAttribute("aria-label", label);
    btn.title = label;
  } else {
    btn.setAttribute("aria-label", h.playAria);
    btn.title = h.playTitle;
  }
}
function renderHomeHero() {
  const info = homeHeroInfo();
  $("home-kicker").textContent = info.kicker;
  $("home-title").textContent = info.title;
  $("home-sub").textContent = info.sub;
  $("home-total").textContent = info.meta;
  $("home-meta-dot").hidden = !info.showTail;
  $("home-meta-tail").hidden = !info.showTail;
  const play = $("home-play");
  play.setAttribute("aria-label", info.playAria);
  play.title = info.playTitle;
  const tune = $("home-tune-open");
  if (tune) {
    const active = homeFilterActive();
    tune.classList.toggle("is-active", active);
    tune.setAttribute("aria-label", active ? `Настроить подборку (${info.filterLabel})` : "Настроить подборку");
    tune.title = active ? "Изменить подборку" : "Выбрать жанр или артистов";
  }
  renderHomePlayState(info);
}
function homeListRequest(uri, count) {
  const qs = new URLSearchParams({ uri: String(uri), start: "0", count: String(count || 4) });
  return api(`/api/list?${qs}`, undefined, 30000).then((r) => {
    const items = Array.isArray(r.items) ? r.items : [];
    return {
      items,
      size: Number.isFinite(+r.size) ? Math.max(+r.size, 0) : items.length,
      error: false,
    };
  });
}
export async function loadHome() {
  if (!store.state.connected) return;
  const gen = ++homeGen;
  const [recent, fav, all] = await Promise.allSettled([
    homeListRequest(HOME_RECENT_URI, 4),
    homeListRequest(HOME_FAV_URI, 4),
    homeListRequest(HOME_ALL_URI, 1),
  ]);
  if (gen !== homeGen || !store.state.connected) return;
  const listOf = (res) => (res.status === "fulfilled" && res.value ? res.value : { items: [], size: 0, error: true });
  const total = all.status === "fulfilled" && all.value && Number.isFinite(all.value.size) ? all.value.size : null;
  homeData = { recent: listOf(recent), fav: listOf(fav), total };
  if (activeHome()) renderHomeData();
  ensureHomeFilterCatalog();
}
export function refreshHomeIfActive(delay) {
  if (!activeHome() || !store.state.connected) return;
  clearTimeout(homeRefreshTimer);
  homeRefreshTimer = setTimeout(() => {
    homeRefreshTimer = 0;
    if (activeHome() && store.state.connected) loadHome();
  }, delay || 0);
}
export function cancelHomeRefresh() {
  clearTimeout(homeRefreshTimer);
  homeRefreshTimer = 0;
}
function buildHomeMosaic(art, list, iconId) {
  const loading = !list;
  const items = list && !list.error ? (list.items || []).slice(0, 4) : [];
  art.replaceChildren();
  art.dataset.count = loading ? "loading" : String(items.length);
  const tileCount = loading ? 4 : items.length;
  for (let i = 0; i < tileCount; i++) {
    const tile = document.createElement("span");
    if (loading) {
      tile.className = "hc-tile is-loading";
    } else {
      const it = items[i];
      tile.className = "hc-tile";
      const letter = document.createElement("span");
      letter.className = "hc-letter";
      letter.textContent = (it.name || "♪").trim().charAt(0).toUpperCase();
      const img = document.createElement("img");
      img.alt = "";
      img.dataset.src = coverApi({ song: it.name, artist: it.artist });
      tile.append(img, letter);
      applyCover(img);
    }
    art.append(tile);
  }
  if (!loading && !items.length) {
    const em = document.createElement("span");
    em.className = "hc-empty-icon";
    em.innerHTML = `<svg aria-hidden="true"><use href="#${iconId}"/></svg>`;
    art.append(em);
  }
}
function buildHomeCard(kind, list, emptyText, openLabel, playLabel, iconId) {
  const card = $(kind === "recent" ? "home-card-recent" : "home-card-fav");
  const open = $(kind === "recent" ? "home-recent-open" : "home-fav-open");
  const playBtn = $(kind === "recent" ? "home-recent-play" : "home-fav-play");
  const art = $(kind === "recent" ? "home-recent-art" : "home-fav-art");
  const desc = $(kind === "recent" ? "home-recent-desc" : "home-fav-desc");
  const count = $(kind === "recent" ? "home-recent-count" : "home-fav-count");
  if (!card || !open || !playBtn || !art || !desc || !count) return;
  const loading = !list;
  card.classList.toggle("is-loading", loading);
  card.setAttribute("aria-busy", loading ? "true" : "false");
  buildHomeMosaic(art, list, iconId);
  const displayDesc = loading ? "Загружаю…" : list.error ? "Нет данных" : homeListDesc(list, emptyText);
  desc.textContent = displayDesc;
  open.title = displayDesc;
  const total = list && !list.error ? list.size || (list.items || []).length : 0;
  count.textContent = loading || list.error || !total ? "" : `${total} ${plural(total, "трек", "трека", "треков")}`;
  const tail = total ? ` (${total} ${plural(total, "трек", "трека", "треков")})` : "";
  open.setAttribute("aria-label", openLabel + tail);
  playBtn.disabled = loading || !!list.error || !total || !store.state.connected;
  playBtn.setAttribute("aria-label", playLabel);
  playBtn.title = playLabel;
}
function renderHomeData() {
  renderHomeHero();
  buildHomeCard(
    "recent",
    homeData ? homeData.recent : null,
    "Пока пусто",
    "Открыть историю",
    "Слушать историю",
    "i-clock",
  );
  buildHomeCard(
    "fav",
    homeData ? homeData.fav : null,
    "Пока пусто",
    "Открыть любимые песни",
    "Слушать любимые песни",
    "i-heart",
  );
}
export function renderHomeView() {
  $("home-view").hidden = false;
  $("crumbs").hidden = true;
  $("hero").hidden = true;
  $("view-head").hidden = true;
  $("seg").hidden = true;
  $("grid").replaceChildren();
  $("grid").hidden = true;
  $("grid").style.display = "";
  $("section-label").hidden = true;
  rowsVirtual.clear();
  $("rows").hidden = true;
  $("more").hidden = true;
  $("view-actions").replaceChildren();
  renderHomeData();
}
async function homePlayAll() {
  if (homePlayBusy || !store.state.connected) return;
  homePlayBusy = true;
  renderHomePlayState();
  const filter = cloneHomeFilter(homeFilter);
  const failMsg = homePlayErrorForFilter(filter);
  try {
    let r;
    if (filter.genre) {
      r = await queueApi({ action: "play_shuffled", source: "home", uri: `2#1@[04]${filter.genre}` });
    } else if (filter.artists.length) {
      let data;
      try {
        data = await ensureCatalog();
      } catch (e) {
        toast(e.message || failMsg);
        return;
      }
      if (reconcileHomeFilterCatalog(data) && activeHome()) renderHomeHero();
      if (!homeFilter.artists.length) {
        toast("Выбранные артисты не найдены в медиатеке");
        return;
      }
      const keys = new Set(homeFilter.artists.map((a) => a.key));
      const tracks = (data.tracks || []).filter((t) => keys.has(t.artist_key));
      if (!tracks.length) {
        toast("У выбранных артистов нет треков");
        return;
      }
      r = await queueApi({ action: "play_shuffled", source: "home", items: catalogQueueItems(tracks) });
    } else {
      r = await queueApi({ action: "play_shuffled", source: "home" });
    }
    if (!r.ok) toast(failMsg);
    else {
      toast(homePlayOkForFilter(filter));
      resyncState();
    }
  } catch (e) {
    toast(e.message || failMsg);
  } finally {
    homePlayBusy = false;
    renderHomePlayState();
  }
}
function homePlayList(uri) {
  if (!store.state.connected) return;
  play({ uri, index: 0 });
}
/* ---- диалог настройки подборки ---- */
export function homeTuneDialogOpen() {
  const d = $("home-tune-dialog");
  return !!(d && (d.open || d.hasAttribute("open")));
}
function homeTuneDraftActive() {
  const d = homeTune.draft;
  return !!(d && (d.genre || d.artists?.length));
}
function homeTuneArtistsText(n) {
  return `${n} ${plural(n, "артист", "артиста", "артистов")}`;
}
function focusHomeTuneTab() {
  const el = $(homeTune.tab === "artists" ? "home-tune-tab-artists" : "home-tune-tab-genre");
  if (el) el.focus({ preventScroll: true });
}
function focusHomeTuneChip(name) {
  const box = $("home-tune-genres");
  if (!box) return;
  for (const b of box.children) {
    if (b.dataset.name === name) {
      b.focus({ preventScroll: true });
      return;
    }
  }
}
function focusHomeTuneArtist(key) {
  const box = $("home-tune-artists");
  if (!box) return;
  for (const b of box.children) {
    if (b.dataset.key === key) {
      b.focus({ preventScroll: true });
      return;
    }
  }
}
function renderHomeTuneSkeleton(box, count, chips) {
  box.replaceChildren();
  box.hidden = false;
  for (let i = 0; i < count; i++) {
    const el = document.createElement("span");
    el.className = chips ? "tune-chip is-loading" : "tune-skel-row";
    el.setAttribute("aria-hidden", "true");
    box.append(el);
  }
}
function renderHomeTuneGenres() {
  const box = $("home-tune-genres"),
    empty = $("home-tune-genres-empty");
  const list = catalog && Array.isArray(catalog.genres) ? catalog.genres : [];
  box.replaceChildren();
  if (!list.length) {
    box.hidden = true;
    empty.hidden = false;
    empty.textContent = "На плеере нет жанров.";
    return;
  }
  empty.hidden = true;
  box.hidden = false;
  for (const g of list) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "tune-chip";
    b.dataset.name = g.name;
    const on = !!homeTune.draft.genre && normText(homeTune.draft.genre) === normText(g.name);
    b.setAttribute("aria-pressed", on ? "true" : "false");
    const nm = document.createElement("span");
    nm.textContent = g.name;
    b.append(nm);
    if (Number.isFinite(g.tracks)) {
      const cnt = document.createElement("small");
      cnt.textContent = String(g.tracks);
      b.append(cnt);
      b.setAttribute("aria-label", `${g.name}, ${g.tracks} ${plural(g.tracks, "трек", "трека", "треков")}`);
    }
    b.onclick = () => homeTunePickGenre(g.name);
    box.append(b);
  }
}
function renderHomeTuneArtists() {
  const box = $("home-tune-artists"),
    empty = $("home-tune-artists-empty");
  const all = catalog && Array.isArray(catalog.artists) ? catalog.artists : [];
  box.replaceChildren();
  if (!all.length) {
    box.hidden = true;
    empty.hidden = false;
    empty.textContent = "На плеере нет артистов.";
    return;
  }
  const q = normText(homeTune.search);
  const list = q ? all.filter((a) => normText(a.name).includes(q)) : all;
  if (!list.length) {
    box.hidden = true;
    empty.hidden = false;
    empty.textContent = "Ничего не найдено.";
    return;
  }
  empty.hidden = true;
  box.hidden = false;
  const picked = new Set(homeTune.draft.artists.map((a) => a.key));
  for (const a of list) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "tune-artist";
    b.dataset.key = a.key;
    const on = picked.has(a.key);
    b.setAttribute("aria-pressed", on ? "true" : "false");
    const av = document.createElement("span");
    av.className = "tune-av";
    av.setAttribute("aria-hidden", "true");
    av.style.cssText = artStyle(a.name);
    const letter = document.createElement("span");
    letter.className = "tune-av-letter";
    letter.textContent = (a.name || "?").trim().charAt(0).toUpperCase();
    const cov = artistCover(a);
    let avImg = null;
    if (cov) {
      avImg = document.createElement("img");
      avImg.alt = "";
      avImg.dataset.src = coverApi(cov);
      if (avImg.dataset.src) av.append(avImg);
      else avImg = null;
    }
    av.append(letter);
    const body = document.createElement("span");
    body.className = "tune-artist-body";
    const nm = document.createElement("b");
    nm.textContent = a.name;
    const cnt = document.createElement("small");
    const n = Number.isFinite(a.tracks) ? a.tracks : 0;
    const countText = `${n} ${plural(n, "трек", "трека", "треков")}`;
    cnt.textContent = countText;
    body.append(nm, cnt);
    const tick = document.createElement("span");
    tick.className = "tune-tick";
    tick.setAttribute("aria-hidden", "true");
    tick.innerHTML = '<svg><use href="#i-check"/></svg>';
    b.append(av, body, tick);
    b.setAttribute("aria-label", `${a.name}, ${countText}`);
    b.onclick = () => homeTuneToggleArtist(a);
    box.append(b);
    if (avImg) applyCover(avImg);
  }
}
function renderHomeTune() {
  const tabGenre = $("home-tune-tab-genre"),
    tabArtists = $("home-tune-tab-artists");
  const d = homeTune.draft || { genre: "", artists: [] };
  const genreTab = homeTune.tab !== "artists";
  tabGenre.setAttribute("aria-selected", genreTab ? "true" : "false");
  tabArtists.setAttribute("aria-selected", genreTab ? "false" : "true");
  tabGenre.tabIndex = genreTab ? 0 : -1;
  tabArtists.tabIndex = genreTab ? -1 : 0;
  tabGenre.classList.toggle("has-pick", !!d.genre);
  tabArtists.classList.toggle("has-pick", !!d.artists?.length);

  const hint = $("home-tune-hint");
  if (homeTune.tab === "artists") {
    hint.textContent = d.genre
      ? `Выбран жанр «${d.genre}» - выбор артистов заменит его.`
      : "Можно выбрать одного или нескольких артистов.";
  } else {
    hint.textContent = d.artists.length
      ? "Выбрано " +
        homeTuneArtistsText(d.artists.length) +
        " - выбор жанра заменит " +
        (d.artists.length === 1 ? "его" : "их") +
        "."
      : "Выберите один жанр - Play включит только его треки.";
  }

  const genrePanel = $("home-tune-panel-genre"),
    artistsPanel = $("home-tune-panel-artists");
  const state = $("home-tune-state"),
    body = $("home-tune-body");
  const searchWrap = $("home-tune-search-wrap"),
    search = $("home-tune-artist-search");
  const busy = homeTune.loading;
  body.setAttribute("aria-busy", busy ? "true" : "false");
  if (homeTune.error && !busy) {
    genrePanel.hidden = true;
    artistsPanel.hidden = true;
    state.hidden = false;
    $("home-tune-state-text").textContent = `Не удалось загрузить жанры и артистов. ${homeTune.error}`;
    $("home-tune-retry").hidden = false;
  } else {
    state.hidden = true;
    genrePanel.hidden = !genreTab;
    artistsPanel.hidden = genreTab;
    if (busy) {
      renderHomeTuneSkeleton($("home-tune-genres"), 6, true);
      renderHomeTuneSkeleton($("home-tune-artists"), 6, false);
      $("home-tune-genres-empty").hidden = true;
      $("home-tune-artists-empty").hidden = true;
      searchWrap.hidden = false;
      search.disabled = true;
    } else {
      search.disabled = false;
      renderHomeTuneGenres();
      renderHomeTuneArtists();
    }
  }

  if (d.genre) $("home-tune-summary").textContent = `Жанр: ${d.genre}`;
  else if (d.artists.length) $("home-tune-summary").textContent = `Выбрано ${homeTuneArtistsText(d.artists.length)}`;
  else $("home-tune-summary").textContent = "Вся медиатека";
  $("home-tune-reset").disabled = busy || !homeTuneDraftActive();
}
function loadHomeTuneCatalog(force) {
  const token = ++homeTune.token;
  homeTune.loading = true;
  homeTune.error = "";
  renderHomeTune();
  ensureCatalog(!!force)
    .then((data) => {
      if (token !== homeTune.token || !homeTuneDialogOpen()) return;
      homeTune.loading = false;
      homeTune.error = "";
      reconcileHomeFilterCatalog(data);
      homeTune.draft = cloneHomeFilter(homeFilter);
      renderHomeTune();
      if (activeHome()) renderHomeHero();
    })
    .catch((e) => {
      if (token !== homeTune.token || !homeTuneDialogOpen()) return;
      homeTune.loading = false;
      homeTune.error = e?.message || "Проверьте связь с плеером";
      renderHomeTune();
    });
}
function openHomeTune() {
  const dlg = $("home-tune-dialog");
  if (!dlg || homeTuneDialogOpen()) return;
  closeOverlayPops();
  homeTune.draft = cloneHomeFilter(homeFilter);
  homeTune.tab = homeTune.draft.artists.length ? "artists" : "genre";
  homeTune.search = "";
  const search = $("home-tune-artist-search");
  if (search) search.value = "";
  if (catalog) {
    homeTune.token++;
    homeTune.loading = false;
    homeTune.error = "";
    const changed = reconcileHomeFilterCatalog(catalog);
    homeTune.draft = cloneHomeFilter(homeFilter);
    renderHomeTune();
    if (changed && activeHome()) renderHomeHero();
  } else {
    loadHomeTuneCatalog();
  }
  if (typeof dlg.showModal === "function") {
    try {
      dlg.showModal();
    } catch {
      dlg.setAttribute("open", "");
    }
  } else {
    dlg.setAttribute("open", "");
  }
  focusHomeTuneTab();
}
export function closeHomeTune() {
  const dlg = $("home-tune-dialog");
  if (!dlg) return;
  const wasOpen = dlg.open || dlg.hasAttribute("open");
  homeTune.token++;
  homeTune.loading = false;
  homeTune.error = "";
  if (typeof dlg.close === "function" && dlg.open) dlg.close();
  else dlg.removeAttribute("open");
  if (wasOpen) {
    const open = $("home-tune-open");
    if (open) open.focus({ preventScroll: true });
  }
}
function homeTuneSetTab(tab, focus) {
  if (tab !== "genre" && tab !== "artists") return;
  if (homeTune.tab !== tab) {
    homeTune.tab = tab;
    const body = $("home-tune-body");
    if (body) body.scrollTop = 0;
    renderHomeTune();
  }
  if (focus) focusHomeTuneTab();
}
function homeTunePickGenre(name) {
  if (homeTune.loading || homeTune.error) return;
  const d = homeTune.draft;
  if (d.genre && normText(d.genre) === normText(name)) d.genre = "";
  else {
    d.genre = name;
    d.artists = [];
  }
  const body = $("home-tune-body"),
    top = body ? body.scrollTop : 0;
  renderHomeTune();
  if (body) body.scrollTop = top;
  focusHomeTuneChip(name);
}
function homeTuneToggleArtist(a) {
  if (homeTune.loading || homeTune.error || !a || !a.key) return;
  const d = homeTune.draft;
  const i = d.artists.findIndex((x) => x.key === a.key);
  if (i >= 0) d.artists.splice(i, 1);
  else {
    d.genre = "";
    d.artists.push({ key: a.key, name: a.name });
  }
  const body = $("home-tune-body"),
    top = body ? body.scrollTop : 0;
  renderHomeTune();
  if (body) body.scrollTop = top;
  focusHomeTuneArtist(a.key);
}
function homeTuneReset() {
  if (homeTune.loading) return;
  homeTune.draft = { genre: "", artists: [] };
  renderHomeTune();
  const done = $("home-tune-done");
  if (done) done.focus({ preventScroll: true });
}
function homeTuneDone() {
  const next = normHomeFilter(homeTune.draft);
  const prev = homeFilter;
  const same =
    next.genre === prev.genre &&
    next.artists.length === prev.artists.length &&
    next.artists.every((a, i) => a.key === prev.artists[i].key && a.name === prev.artists[i].name);
  homeFilter = next;
  if (!same) saveHomeFilter();
  closeHomeTune();
  if (activeHome()) renderHomeHero();
}
$("home-play").onclick = () => {
  if (homePlayBusy || !store.state.connected) return;
  if (homeShuffleActive()) {
    control("toggle");
    return;
  }
  homePlayAll();
};
$("home-recent-open").onclick = () => push(HOME_RECENT_URI, "История");
$("home-fav-open").onclick = () => push(HOME_FAV_URI, "Любимые песни");
$("home-recent-play").onclick = () => homePlayList(HOME_RECENT_URI);
$("home-fav-play").onclick = () => homePlayList(HOME_FAV_URI);
$("home-tune-open").onclick = openHomeTune;
$("home-tune-close").onclick = closeHomeTune;
$("home-tune-done").onclick = homeTuneDone;
$("home-tune-reset").onclick = homeTuneReset;
$("home-tune-retry").onclick = () => loadHomeTuneCatalog();
$("home-tune-tab-genre").onclick = () => homeTuneSetTab("genre", false);
$("home-tune-tab-artists").onclick = () => homeTuneSetTab("artists", false);
$("home-tune-tabs").addEventListener("keydown", (e) => {
  const k = e.key;
  if (k !== "ArrowLeft" && k !== "ArrowRight" && k !== "Home" && k !== "End") return;
  e.preventDefault();
  let i = homeTune.tab === "artists" ? 1 : 0;
  if (k === "ArrowLeft") i = (i + 1) % 2;
  else if (k === "ArrowRight") i = (i + 1) % 2;
  else i = k === "Home" ? 0 : 1;
  homeTuneSetTab(i === 1 ? "artists" : "genre", true);
});
$("home-tune-artist-search").addEventListener("input", (e) => {
  homeTune.search = e.target.value || "";
  if (homeTune.loading || homeTune.error) return;
  renderHomeTuneArtists();
  const body = $("home-tune-body");
  if (body) body.scrollTop = 0;
});
$("home-tune-dialog").addEventListener("click", (e) => {
  if (e.target === $("home-tune-dialog")) closeHomeTune();
});
$("home-tune-dialog").addEventListener("cancel", (e) => {
  e.preventDefault();
  closeHomeTune();
});
