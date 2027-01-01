import { api } from "./api.js";
import {
  catalogAlbumTracks as albumTracksOf,
  catalogAlbumByKey,
  catalogArtistByKey,
  findCatalogAlbum as findAlbumInCatalog,
  findCatalogArtist as findArtistInCatalog,
} from "./catalog-utils.js";
import { navIndexOf } from "./constants.js";
import { showContextMenu, showTrackMenu } from "./context-menu.js";
import { applyCover, coverApi, coverUrl } from "./covers.js";
import { $, actBtn } from "./dom.js";
import { artStyle, plural } from "./format.js";
import { rowsVirtual } from "./lists.js";
import { load, push, recordNavHistory, saveCurrentNavScroll, setActiveNav, setStack, stack } from "./navigation.js";
import { setOverlay } from "./overlay.js";
import { play } from "./player.js";
import { catalogQueueItems, queueAdd, queueApi } from "./queue.js";
import { store } from "./state.js";
import { toast } from "./toast.js";

/* ======================================================= каталог артистов/альбомов */
/* Сервер собирает весь список песен и группирует его по папкам: артист - верхняя
   папка, альбом - подпапка. Так фиты из тегов «A, B, feat. C» не плодят
   отдельные карточки, а обложки берутся у альбомов. */
export let catalog = null;
let catalogPromise = null;
export function resetCatalog() {
  catalog = null;
  catalogPromise = null;
}
export function ensureCatalog(force) {
  if (catalog && !force) return Promise.resolve(catalog);
  if (catalogPromise) return catalogPromise;
  const qs = force ? "?refresh=1" : "";
  catalogPromise = api(`/api/catalog${qs}`, undefined, 60000)
    .then((data) => {
      catalog = data;
      catalogPromise = null;
      return data;
    })
    .catch((e) => {
      catalogPromise = null;
      throw e;
    });
  return catalogPromise;
}
export function catalogRoot(view) {
  return { view, title: view === "albums" ? "Альбомы" : "Артисты" };
}
export function catalogAlbum(key) {
  return catalogAlbumByKey(catalog, key);
}
export function catalogArtist(key) {
  return catalogArtistByKey(catalog, key);
}
export function catalogAlbumTracks(key) {
  return albumTracksOf(catalog, key);
}
export function findCatalogArtistByName(name) {
  return findArtistInCatalog(catalog, name);
}
export function findCatalogAlbumByName(name) {
  return findAlbumInCatalog(catalog, name);
}

export function pushCatalogArtist(artist) {
  saveCurrentNavScroll();
  const root = stack[0] && stack[0].view === "albums" ? catalogRoot("albums") : catalogRoot("artists");
  setStack([root, { view: "catalog-artist", title: artist.name, artistKey: artist.key }]);
  setActiveNav(navIndexOf(root.view === "albums" ? "1#0@[05]" : "1#0@[03]"));
  $("seg").hidden = true;
  recordNavHistory();
  load(true);
}
export function pushCatalogAlbum(album) {
  saveCurrentNavScroll();
  const root = stack[0] && stack[0].view === "albums" ? catalogRoot("albums") : catalogRoot("artists");
  setStack([
    root,
    { view: "catalog-artist", title: album.artist, artistKey: album.artist_key },
    { view: "catalog-album", title: album.name, albumKey: album.key },
  ]);
  setActiveNav(navIndexOf(root.view === "albums" ? "1#0@[05]" : "1#0@[03]"));
  $("seg").hidden = true;
  recordNavHistory();
  load(true);
}
export function openCatalogArtist(artist) {
  pushCatalogArtist(artist);
}
export function openCatalogAlbum(album) {
  pushCatalogAlbum(album);
}

export function artistCover(artist) {
  if (artist.cover_album) return { album: artist.cover_album, artist: artist.cover_artist };
  if (artist.cover_song) return { song: artist.cover_song, artist: artist.cover_artist };
  return null;
}
export function albumCover(album) {
  if (album.cover_album) return { album: album.cover_album, artist: album.cover_artist };
  if (album.cover_song) return { song: album.cover_song, artist: album.cover_artist };
  return null;
}
function catalogCard(o) {
  const b = document.createElement("button");
  b.type = "button";
  b.className = "card";
  b.innerHTML =
    '<div class="art" style="' +
    artStyle(o.title) +
    '"><span class="letter"></span>' +
    '<span class="playover"><svg><use href="#i-play"/></svg></span></div>' +
    '<div class="cname"></div><div class="csub"></div>';
  const art = b.querySelector(".art");
  if (o.cover) {
    const img = document.createElement("img");
    img.alt = "";
    img.dataset.src = coverApi(o.cover);
    if (img.dataset.src) {
      art.prepend(img);
      applyCover(img);
    }
  }
  b.querySelector(".letter").textContent = (o.title || "♪").trim().charAt(0).toUpperCase();
  b.querySelector(".cname").textContent = o.title || "(без названия)";
  b.querySelector(".csub").textContent = o.sub || "";
  /** @type {HTMLElement} */ (b.querySelector(".playover")).onclick = (e) => {
    e.stopPropagation();
    if (o.onPlay) o.onPlay();
  };
  b.onclick = o.onClick;
  if (o.onQueue) {
    b.oncontextmenu = (e) => {
      e.preventDefault();
      e.stopPropagation();
      showContextMenu(
        e.clientX,
        e.clientY,
        [
          { label: "Слушать", action: () => o.onPlay?.() },
          { sep: true },
          { label: "Играть следующим", action: () => o.onQueue("next") },
          { label: "В конец очереди", action: () => o.onQueue("end") },
        ],
        e.currentTarget || document.activeElement,
      );
    };
  }
  return b;
}
function catalogArtistUri(artist) {
  return `2#1@[03]${artist.name}`;
}
function catalogArtistCard(artist) {
  const tracks = catalog.tracks.filter((t) => t.artist_key === artist.key);
  return catalogCard({
    title: artist.name,
    sub:
      artist.albums +
      " " +
      plural(artist.albums, "альбом", "альбома", "альбомов") +
      " · " +
      artist.tracks +
      " " +
      plural(artist.tracks, "трек", "трека", "треков"),
    cover: artistCover(artist),
    onClick: () => pushCatalogArtist(artist),
    onPlay: () => play({ uri: catalogArtistUri(artist), index: 0 }),
    onQueue: (position) => queueAdd(catalogQueueItems(tracks), position),
  });
}
function catalogAlbumCard(album, artistPage) {
  const sub = artistPage
    ? [album.year, `${album.tracks} ${plural(album.tracks, "трек", "трека", "треков")}`].filter(Boolean).join(" · ")
    : `${album.artist} · ${album.tracks} ${plural(album.tracks, "трек", "трека", "треков")}`;
  const tracks = catalogAlbumTracks(album.key);
  return catalogCard({
    title: album.name,
    sub,
    cover: albumCover(album),
    onClick: () => pushCatalogAlbum(album),
    onPlay: () => {
      if (tracks[0]) playCatalogTrack(tracks[0], album);
    },
    onQueue: (position) => queueAdd(catalogQueueItems(tracks, album), position),
  });
}
async function playCatalogTrack(track, album) {
  if (!track) return;
  const al = album || catalogAlbum(track.album_key);
  // URI альбома нужен, чтобы в очередь плеера встал весь альбом; без имени
  // устройства надёжнее общий список песен, чем несуществующий альбом.
  const uri = al?.device ? `2#1@[05]${al.device}` : "1#1@[01]";
  await play({ uri, uuid: track.uuid });
}
function catalogTrackRow(track, i, album) {
  const li = document.createElement("li"),
    b = document.createElement("button");
  b.className = "row";
  b.dataset.uuid = track.uuid;
  b.dataset.index = i + 1;
  b.innerHTML =
    '<span class="idx"></span>' +
    '<span class="thumb" style="' +
    artStyle(track.name) +
    '"></span>' +
    '<span class="meta"><b></b><span></span></span>' +
    '<span class="rowplay"><svg><use href="#i-play"/></svg></span>';
  b.querySelector(".idx").textContent = i + 1;
  const thumb = b.querySelector(".thumb");
  thumb.textContent = (track.name || "♪").trim().charAt(0).toUpperCase();
  const cover = albumCover(album);
  if (cover) {
    const img = document.createElement("img");
    img.alt = "";
    img.dataset.src = coverApi(cover);
    thumb.prepend(img);
    applyCover(img);
  }
  b.querySelector(".meta b").textContent = track.name;
  b.querySelector(".meta span").textContent = track.artist || album.artist || "";
  b.onclick = () => playCatalogTrack(track, album);
  const al = album || catalogAlbum(track.album_key);
  const queueUri = al?.device ? `2#1@[05]${al.device}` : "1#1@[01]";
  b.oncontextmenu = (e) =>
    showTrackMenu(e, {
      uri: queueUri,
      uuid: track.uuid,
      name: track.name,
      artist: track.artist || al?.artist || "",
      album: al?.name || "",
    });
  li.append(b);
  return li;
}

/* ---- hero-шапка страниц артиста и альбома ---- */
let heroGen = 0;
function heroMetaSep() {
  const s = document.createElement("span");
  s.textContent = "·";
  s.setAttribute("aria-hidden", "true");
  return s;
}
export function setHero(opts) {
  const hero = $("hero"),
    head = $("view-head");
  const gen = ++heroGen;
  if (!opts) {
    if (hero) {
      hero.hidden = true;
      hero.replaceChildren();
    }
    if (head) head.hidden = false;
    return;
  }
  if (!hero) return;
  hero.hidden = false;
  if (head) head.hidden = true;
  hero.replaceChildren();
  const bg = document.createElement("div");
  bg.className = "hero-bg";
  bg.setAttribute("aria-hidden", "true");
  const art = document.createElement("div");
  art.className = "hero-art";
  art.style.background = artStyle(opts.title || "♪");
  const letter = document.createElement("span");
  letter.className = "hero-letter";
  letter.textContent = (opts.title || "♪").trim().charAt(0).toUpperCase();
  art.append(letter);
  if (opts.cover) {
    const raw = coverApi(opts.cover);
    const src = coverUrl(raw);
    const img = document.createElement("img");
    img.alt = "";
    img.dataset.src = raw;
    art.prepend(img);
    applyCover(img);
    const probe = new Image();
    probe.onload = () => {
      if (gen !== heroGen) return;
      bg.style.backgroundImage = `url(${src})`;
    };
    probe.src = src;
  }
  const info = document.createElement("div");
  info.className = "hero-info";
  const kicker = document.createElement("p");
  kicker.className = "hero-kicker";
  kicker.textContent = opts.kicker || "";
  const title = document.createElement("h1");
  title.className = "hero-title";
  title.textContent = opts.title || "";
  const meta = document.createElement("p");
  meta.className = "hero-meta";
  meta.append(...(opts.metaNodes || []).filter(Boolean));
  const actions = document.createElement("div");
  actions.className = "hero-actions";
  actions.append(...(opts.actions || []).filter(Boolean));
  info.append(kicker, title, meta, actions);
  hero.append(bg, art, info);
}

export function renderCatalogView(v) {
  const grid = $("grid"),
    rows = $("rows"),
    acts = $("view-actions");
  const section = $("section-label");
  grid.replaceChildren();
  acts.replaceChildren();
  grid.style.display = "";
  section.hidden = true;
  $("more").hidden = true;
  rowsVirtual.clear();
  if (!catalog) {
    setHero(null);
    $("view-count").textContent = "";
    rowsVirtual.set({ items: [], emptyText: "Загрузка каталога…" });
    return;
  }
  if (v.view === "artists") {
    setHero(null);
    $("view-count").textContent =
      catalog.artists.length +
      " " +
      plural(catalog.artists.length, "артист", "артиста", "артистов") +
      " · " +
      catalog.songs +
      " " +
      plural(catalog.songs, "трек", "трека", "треков");
    for (const artist of catalog.artists) grid.append(catalogArtistCard(artist));
    return;
  }
  if (v.view === "albums") {
    setHero(null);
    $("view-count").textContent =
      catalog.albums.length +
      " " +
      plural(catalog.albums.length, "альбом", "альбома", "альбомов") +
      " · " +
      catalog.songs +
      " " +
      plural(catalog.songs, "трек", "трека", "треков");
    for (const album of catalog.albums) grid.append(catalogAlbumCard(album));
    return;
  }
  if (v.view === "catalog-artist") {
    const artist = catalogArtist(v.artistKey);
    if (!artist) {
      setHero(null);
      rowsVirtual.set({ items: [], emptyText: "Артист не найден" });
      return;
    }
    const albums = catalog.albums.filter((a) => a.artist_key === v.artistKey);
    const tracks = catalog.tracks.filter((t) => t.artist_key === v.artistKey);
    const trackWord = `${tracks.length} ${plural(tracks.length, "трек", "трека", "треков")}`;
    const albumWord = `${albums.length} ${plural(albums.length, "альбом", "альбома", "альбомов")}`;
    $("view-count").textContent = `${trackWord} · ${albumWord}`;
    $("view-title").textContent = artist.name;
    const meta = [document.createElement("span"), heroMetaSep(), document.createElement("span")];
    meta[0].textContent = trackWord;
    meta[2].textContent = albumWord;
    const playBtn = actBtn("Слушать", () => {
      if (tracks.length) play({ uri: catalogArtistUri(artist), index: 0 });
    });
    playBtn.disabled = !tracks.length;
    const shuffleBtn = actBtn(
      "Вперемешку",
      () => {
        if (tracks.length) playShuffled({ items: catalogQueueItems(tracks) });
      },
      true,
    );
    shuffleBtn.disabled = !tracks.length;
    const queueBtn = actBtn("В очередь", () => queueAdd(catalogQueueItems(tracks), "end"), true);
    queueBtn.disabled = !tracks.length;
    const nextBtn = actBtn("Играть следующими", () => queueAdd(catalogQueueItems(tracks), "next"), true);
    nextBtn.disabled = !tracks.length;
    setHero({
      kicker: "Артист",
      title: artist.name,
      cover: artistCover(artist),
      metaNodes: meta,
      actions: [playBtn, shuffleBtn, queueBtn, nextBtn],
    });
    for (const album of albums) grid.append(catalogAlbumCard(album, true));
    if (!albums.length) grid.style.display = "none";
    else grid.style.display = "";
    if (tracks.length) {
      section.hidden = false;
      section.textContent = "Треки";
    }
    rowsVirtual.set({
      items: tracks,
      emptyText: "Треков нет",
      render: (track, i) => catalogTrackRow(track, i, catalogAlbum(track.album_key) || { artist: artist.name }),
      prefetch: (track) => {
        const al = catalogAlbum(track.album_key);
        return al ? albumCover(al) : null;
      },
    });
    return;
  }
  if (v.view === "catalog-album") {
    const album = catalogAlbum(v.albumKey);
    if (!album) {
      setHero(null);
      rowsVirtual.set({ items: [], emptyText: "Альбом не найден" });
      return;
    }
    const tracks = catalogAlbumTracks(v.albumKey);
    const artist = catalogArtist(album.artist_key);
    const trackWord = `${tracks.length} ${plural(tracks.length, "трек", "трека", "треков")}`;
    $("view-count").textContent = `${trackWord} · ${album.artist}`;
    $("view-title").textContent = album.name;
    const meta = [];
    if (album.artist) {
      if (artist) {
        const who = document.createElement("button");
        who.type = "button";
        who.textContent = album.artist;
        who.title = "Открыть артиста";
        who.onclick = () => openCatalogArtist(artist);
        meta.push(who);
      } else {
        const who = document.createElement("span");
        who.textContent = album.artist;
        meta.push(who);
      }
    }
    if (album.year) {
      if (meta.length) meta.push(heroMetaSep());
      const y = document.createElement("span");
      y.textContent = String(album.year);
      meta.push(y);
    }
    if (meta.length) meta.push(heroMetaSep());
    const cnt = document.createElement("span");
    cnt.textContent = trackWord;
    meta.push(cnt);
    const playBtn = actBtn("Слушать", () => {
      if (tracks[0]) playCatalogTrack(tracks[0], album);
    });
    playBtn.disabled = !tracks.length;
    const shuffleBtn = actBtn(
      "Вперемешку",
      () => {
        if (tracks.length) playShuffled({ items: catalogQueueItems(tracks, album) });
      },
      true,
    );
    shuffleBtn.disabled = !tracks.length;
    const queueBtn = actBtn("В очередь", () => queueAdd(catalogQueueItems(tracks, album), "end"), true);
    queueBtn.disabled = !tracks.length;
    const nextBtn = actBtn("Играть следующими", () => queueAdd(catalogQueueItems(tracks, album), "next"), true);
    nextBtn.disabled = !tracks.length;
    const cover = albumCover(album);
    setHero({
      kicker: "Альбом",
      title: album.name,
      cover,
      metaNodes: meta,
      actions: [playBtn, shuffleBtn, queueBtn, nextBtn],
    });
    grid.style.display = "";
    rowsVirtual.set({
      items: tracks,
      emptyText: "Список пуст",
      render: (track, i) => catalogTrackRow(track, i, album),
      prefetch: () => cover,
    });
  }
}

export async function openTrackTarget(e, src) {
  if (e) e.stopPropagation();
  const m = src?.meta || store.state.meta || {};
  const uuid = src && src.uuid !== undefined ? src.uuid : store.state.uuid;
  setOverlay(false);
  let data = null;
  if (!catalog) toast("Ищу трек в каталоге…");
  try {
    data = await ensureCatalog();
  } catch (err) {
    toast(err.message);
  }
  if (data) {
    const track = uuid ? data.tracks.find((t) => t.uuid === uuid) : null;
    if (track) {
      const album = catalogAlbum(track.album_key);
      if (album?.folder) return openCatalogAlbum(album);
      const artist = catalogArtist(track.artist_key);
      if (artist) return openCatalogArtist(artist);
    }
    const album = findCatalogAlbumByName(m.album);
    if (album) return openCatalogAlbum(album);
    const artist = findCatalogArtistByName(m.artist);
    if (artist) return openCatalogArtist(artist);
  }
  if (m.album) push(`2#1@[05]${m.album}`, m.album);
  else if (m.artist) push(`3#0@[03]${m.artist}@[05]`, m.artist);
}
export async function openTrackArtist(e, src) {
  if (e) e.stopPropagation();
  const m = src?.meta || store.state.meta || {};
  const uuid = src && src.uuid !== undefined ? src.uuid : store.state.uuid;
  setOverlay(false);
  let data = null;
  if (!catalog) toast("Ищу артиста в каталоге…");
  try {
    data = await ensureCatalog();
  } catch (err) {
    toast(err.message);
  }
  if (data) {
    const track = uuid ? data.tracks.find((t) => t.uuid === uuid) : null;
    let artist = track ? catalogArtist(track.artist_key) : null;
    if (!artist) artist = findCatalogArtistByName(m.artist);
    if (artist) return openCatalogArtist(artist);
  }
  if (m.artist) push(`3#0@[03]${m.artist}@[05]`, m.artist);
}
/* «Вперемешку»: собираем перемешанную очередь на мосту и запускаем её с
   начала. R1 остаётся в обычном режиме «подряд» и получает play_uuid. */
export function shuffleList(v) {
  const total = v.size || (v.items ? v.items.length : 0);
  if (!total) return;
  playShuffled({ uri: v.uri });
}
async function playShuffled(body) {
  try {
    const r = await queueApi(Object.assign({ action: "play_shuffled" }, body));
    if (!r.ok) toast("Не удалось запустить вперемешку");
  } catch (e) {
    toast(e.message || "Не удалось запустить вперемешку");
  }
}

$("ov-title").onclick = openTrackTarget;
$("ov-artist").onclick = openTrackArtist;
