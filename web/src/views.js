import { api } from "./api.js";
import { renderCatalogView, setHero, shuffleList } from "./catalog.js";
import { HOME_VIEW, navIndexOf, QUEUE_VIEW, ROOT_FILES, SETTINGS_VIEW } from "./constants.js";
import { showContextMenu, showTrackMenu } from "./context-menu.js";
import { albumFromUri, applyCover, artistFromUri, coverApi } from "./covers.js";
import { $, actBtn } from "./dom.js";
import { artStyle, ext, plural } from "./format.js";
import { renderHomeView } from "./home.js";
import { markPlaying, rowsVirtual } from "./lists.js";
import { activeNav, load, openNav, popTo, push, recordNavHistory, saveCurrentNavScroll, stack } from "./navigation.js";
import { play } from "./player.js";
import { queueAddList, renderQueueView } from "./queue.js";
import { attachCoverImg, searchListFirstCover } from "./search.js";
import { renderSettingsView } from "./settings.js";
import { toast } from "./toast.js";
import { catOf, childUri, fileChildUri, isAudioFile, isFiles, songsUriForCard, trackFormat } from "./uris.js";

let lastViewAnimKey = "";
function animateViewEnter(key) {
  if (key === lastViewAnimKey) return;
  lastViewAnimKey = key;
  const el = document.querySelector(".content-inner");
  if (!el) return;
  el.classList.remove("view-enter");
  void (/** @type {HTMLElement} */ (el).offsetWidth);
  el.classList.add("view-enter");
}
export function renderView(loading) {
  const v = stack[stack.length - 1];
  if (!v) return;
  animateViewEnter(stack.map((s) => `${s.view || "list"}:${s.uri || s.title || ""}`).join(">"));
  const rowsEl = $("rows");
  rowsEl.classList.toggle("settings-mode", v.view === SETTINGS_VIEW);
  /* хлебные крошки */
  const cr = $("crumbs");
  cr.hidden = v.view === SETTINGS_VIEW || v.view === HOME_VIEW;
  cr.replaceChildren();
  const rootIsHome = stack[0] && stack[0].view === HOME_VIEW;
  if (!rootIsHome) {
    const home = document.createElement("button");
    home.textContent = activeNav === navIndexOf(HOME_VIEW) ? "Главная" : "Медиатека";
    home.onclick = () => openNav(activeNav);
    cr.append(home);
  }
  stack.forEach((s, i) => {
    if (!rootIsHome || i > 0) {
      const sep = document.createElement("span");
      sep.className = "sep";
      sep.textContent = "/";
      cr.append(sep);
    }
    const b = document.createElement("button");
    b.textContent = s.title;
    if (i < stack.length - 1) b.onclick = () => popTo(i);
    else b.style.color = "var(--text)";
    cr.append(b);
  });

  const homeEl = $("home-view");
  if (homeEl) homeEl.hidden = true;
  $("rows").hidden = false;
  $("grid").hidden = false;
  $("view-title").textContent = v.title;
  if (v.view === HOME_VIEW) {
    setHero(null);
    renderHomeView();
    return;
  }
  if (v.view === QUEUE_VIEW) {
    setHero(null);
    renderQueueView({ scroll: true });
    return;
  }
  if (v.view === SETTINGS_VIEW) {
    setHero(null);
    renderSettingsView();
    return;
  }
  if (v.view) {
    renderCatalogView(v);
    markPlaying();
    return;
  }
  setHero(null);
  $("view-count").textContent =
    v.size == null
      ? ""
      : `${v.size} ${
          v.kind === "songs"
            ? plural(v.size, "трек", "трека", "треков")
            : plural(v.size, "элемент", "элемента", "элементов")
        }`;

  /* действия */
  const acts = $("view-actions");
  acts.replaceChildren();
  if (v.kind === "songs" && v.size > 0) {
    acts.append(actBtn("Слушать", () => play({ uri: v.uri, index: 0 })));
    acts.append(actBtn("Вперемешку", () => shuffleList(v), true));
  }
  const artistAlbums = /^3#0@\[(03|04)\](.*)@\[05\]$/.exec(v.uri);
  if (artistAlbums)
    acts.append(actBtn("Все треки", () => push(`2#1@[${artistAlbums[1]}]${artistAlbums[2]}`, "Все треки"), true));

  if (loading) {
    $("grid").replaceChildren();
    rowsVirtual.set({ items: [], emptyText: "Загрузка…" });
    $("more").hidden = true;
    return;
  }

  /* рендер: длинные списки виртуализированы, карточки рисуются как раньше */
  const grid = $("grid");
  grid.replaceChildren();
  if (v.kind === "tracks") {
    // вложенные треки CUE/ISO
    rowsVirtual.set({
      items: v.items,
      emptyText: "Список пуст",
      render: (tr) => trackRow(tr, v),
    });
  } else if (v.kind === "songs") {
    const album = albumFromUri(v.uri);
    const artist = artistFromUri(v.uri);
    rowsVirtual.set({
      items: v.items,
      emptyText: "Список пуст",
      render: (it, i) => songRow(v, it, i),
      prefetch: (it) => (album ? { album, artist } : { song: it.name, artist: it.artist }),
    });
  } else if (isFiles(v.uri)) {
    // папки и файлы
    rowsVirtual.set({
      items: v.items,
      emptyText: "Список пуст",
      render: (it) => fileRow(v, it),
    });
  } else {
    // список списков: альбомы/артисты/жанры
    rowsVirtual.clear();
    v.items.forEach((it) => {
      grid.append(cardCell(v, it));
    });
    if (!v.items.length) grid.append(emptyGrid());
  }
  $("more").hidden = !(v.size > v.items.length);
  $("more").textContent = `Показать ещё (${v.size - v.items.length})`;
  markPlaying();
}

function emptyGrid() {
  const d = document.createElement("div");
  d.className = "empty";
  d.style.gridColumn = "1/-1";
  d.textContent = "Список пуст";
  return d;
}
function cardCell(v, it) {
  const b = document.createElement("button");
  b.className = "card";
  /* обложка - только там, где карточка действительно альбом: списки артистов,
     жанров и плейлистов остаются с плитками */
  const isAlbumCard = catOf(v.uri) === "05" || /@\[05\]$/.test(v.uri);
  const searchTail = /^3#0@\[07\].*@\[(\d\d)\]$/.exec(v.uri);
  const searchCat = searchTail ? searchTail[1] : "";
  const sub = isFiles(v.uri)
    ? ""
    : v.uri === "2#0@[06]\\"
      ? ""
      : it.data
        ? `${it.data} ${plural(it.data, "трек", "трека", "треков")}`
        : "";
  b.innerHTML =
    '<div class="art" style="' +
    artStyle(it.name) +
    '"><span class="letter"></span>' +
    '<span class="playover"><svg><use href="#i-play"/></svg></span></div>' +
    '<div class="cname"></div><div class="csub"></div>';
  if (isAlbumCard) {
    const img = document.createElement("img");
    img.alt = "";
    img.dataset.src = coverApi({ album: it.name, artist: artistFromUri(v.uri) });
    b.querySelector(".art").prepend(img);
    applyCover(img);
  } else if (searchCat === "03" || searchCat === "04") {
    /* в результатах поиска у артистов и жанров тоже обложки: берём её
       у первой песни списка */
    const songsUri = (searchCat === "03" ? "2#1@[03]" : "2#1@[04]") + it.name;
    searchListFirstCover(songsUri).then((cover) => {
      if (cover && b.isConnected) attachCoverImg(b.querySelector(".art"), cover);
    });
  }
  b.querySelector(".letter").textContent = (it.name || "♪").trim().charAt(0).toUpperCase();
  b.querySelector(".cname").textContent = it.name || "(без названия)";
  b.querySelector(".csub").textContent = sub;
  /** @type {HTMLElement} */ (b.querySelector(".playover")).onclick = (e) => {
    e.stopPropagation();
    play({ uri: childUri(v.uri, it), index: 0 });
  };
  b.onclick = () => push(childUri(v.uri, it), it.name);
  const queueUri = songsUriForCard(v, it);
  b.oncontextmenu = (e) => {
    e.preventDefault();
    e.stopPropagation();
    /** @type {any[]} */
    const entries = [{ label: "Слушать", action: () => play({ uri: childUri(v.uri, it), index: 0 }) }];
    if (queueUri) {
      entries.push(
        { sep: true },
        { label: "Играть следующим", action: () => queueAddList(queueUri, "next") },
        { label: "В конец очереди", action: () => queueAddList(queueUri, "end") },
      );
    }
    showContextMenu(e.clientX, e.clientY, entries, e.currentTarget || document.activeElement);
  };
  return b;
}
function songRow(v, it, i) {
  const li = document.createElement("li"),
    b = document.createElement("button");
  b.className = "row";
  b.dataset.uuid = it.uuid;
  b.innerHTML =
    '<span class="idx"></span>' +
    '<span class="thumb" style="' +
    artStyle(it.name) +
    '"></span>' +
    '<span class="meta"><b></b><span></span></span>' +
    '<span class="badge"></span>' +
    '<span class="rowplay"><svg><use href="#i-play"/></svg></span>';
  b.querySelector(".idx").textContent = i + 1;
  b.dataset.index = i + 1;
  b.querySelector(".thumb").textContent = (it.name || "♪").trim().charAt(0).toUpperCase();
  const album = albumFromUri(v.uri);
  const img = document.createElement("img");
  img.alt = "";
  img.dataset.src = album
    ? coverApi({ album, artist: artistFromUri(v.uri) })
    : coverApi({ song: it.name, artist: it.artist });
  b.querySelector(".thumb").prepend(img);
  applyCover(img);
  b.querySelector(".meta b").textContent = it.name || "(без названия)";
  b.querySelector(".meta span").textContent = it.artist || "";
  b.querySelector(".badge").textContent = [trackFormat(it.uuid), it.sample_bits ? `${it.sample_bits} бит` : ""]
    .filter(Boolean)
    .join(" · ");
  b.onclick = () => play({ uri: v.uri, uuid: it.uuid });
  b.oncontextmenu = (e) =>
    showTrackMenu(e, {
      uri: v.uri,
      uuid: it.uuid,
      name: it.name || "",
      artist: it.artist || "",
      album: album || "",
    });
  li.append(b);
  return li;
}

function fileRow(v, it) {
  const li = document.createElement("li"),
    b = document.createElement("button");
  b.className = "row";
  b.innerHTML =
    '<span class="idx"><svg width="15" height="15" viewBox="0 0 24 24" fill="currentColor" style="display:block;margin:auto"><use href="#' +
    (it.data ? "i-note" : "i-folder") +
    '"/></svg></span>' +
    '<span class="meta"><b></b><span></span></span>';
  const isRoot = v.uri === ROOT_FILES;
  b.querySelector(".meta b").textContent = it.name;
  if (isRoot) {
    const [tot, free] = String(it.uuid).split("-");
    b.querySelector(".meta span").textContent = tot && free ? `Свободно ${free} ГБ из ${tot}` : "";
    b.onclick = () => push(fileChildUri(v.uri, it), it.name);
  } else if (isAudioFile(it)) {
    b.querySelector(".meta span").textContent = ext(it.uuid);
    if (/\.cue$/i.test(it.uuid)) {
      b.onclick = () => openTracks(v.uri.slice(8), it);
    } else {
      b.onclick = () => play({ uri: v.uri, uuid: it.uuid });
      b.oncontextmenu = (e) =>
        showTrackMenu(e, {
          uri: v.uri,
          uuid: it.uuid,
          name: it.name || "",
        });
    }
  } else {
    b.querySelector(".meta span").textContent = "Папка";
    b.onclick = () => push(fileChildUri(v.uri, it), it.name);
  }
  li.append(b);
  return li;
}

function trackRow(tr, v) {
  const li = document.createElement("li"),
    b = document.createElement("button");
  b.className = "row";
  b.innerHTML = '<span class="idx"></span><span class="meta"><b></b></span>';
  b.querySelector(".idx").textContent = tr.number;
  b.querySelector(".meta b").textContent = tr.name;
  b.onclick = () => play({ dir: v.dir, file: v.file, track: tr.uuid });
  b.oncontextmenu = (e) =>
    showTrackMenu(e, {
      dir: v.dir,
      file: v.file,
      track: tr.uuid,
      name: tr.name || "",
    });
  li.append(b);
  return li;
}

async function openTracks(dir, it) {
  try {
    const { tracks } = await api(`/api/tracks?${new URLSearchParams({ dir, file: it.uuid })}`);
    if (!Array.isArray(tracks) || !tracks.length) return play({ uri: `2#0@[06]${dir}`, uuid: it.uuid });
    saveCurrentNavScroll();
    stack.push({
      uri: `cue:${it.uuid}`,
      title: it.name,
      kind: "tracks",
      dir,
      file: it.uuid,
      items: tracks,
      size: tracks.length,
    });
    recordNavHistory();
    renderView(false);
  } catch (e) {
    toast(e.message);
  }
}

$("more").onclick = () => load(false);
