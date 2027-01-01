import { api } from "./api.js";
import { catalogAlbum, openTrackArtist, openTrackTarget } from "./catalog.js";
import { MODES, navIndexOf, QUEUE_VIEW } from "./constants.js";
import { showContextMenu } from "./context-menu.js";
import { applyCover, coverApi } from "./covers.js";
import { $, actBtn } from "./dom.js";
import { artStyle, plural } from "./format.js";
import { markPlaying, qpanelVirtual, rowsVirtual } from "./lists.js";
import { stack } from "./navigation.js";
import { syncTitlebarContrast } from "./overlay.js";
import { closeOverlayPops } from "./overlay-menu.js";
import { queueMode, queueSignature, queueSnapshotForUndo } from "./queue-model.js";
import { store } from "./state.js";
import { toast } from "./toast.js";

export { queueMode, queueSignature };

let queueSig = "";
/* ---- клиентская очередь: R1 получает только play_uuid на конкретный трек ---- */
function queueState() {
  return (
    store.state.queue || { items: null, pos: -1, owner: false, count: 0, version: -1, mode: 1, awaiting_confirm: false }
  );
}
export function updateQueueNav() {
  const q = queueState();
  const name = q.count ? `Очередь · ${q.count}` : "Очередь";
  const qi = navIndexOf(QUEUE_VIEW);
  const b = qi >= 0 ? document.querySelector(`#nav button[data-nav="${qi}"]`) : null;
  if (b) {
    b.children[1].textContent = name;
    b.setAttribute("aria-label", name + (q.owner ? ", играет" : ""));
  }
  for (const badge of [$("q-badge"), $("ov-q-badge")]) {
    if (!badge) continue;
    badge.hidden = !q.count;
    badge.textContent = q.count > 99 ? "99+" : String(q.count || "");
  }
  for (const btn of [$("btn-queue"), $("ov-queue")]) {
    if (btn) btn.setAttribute("aria-label", name + (q.owner ? ", играет" : ""));
  }
}
function applyQueue(q) {
  if (!q) return false;
  const cur = store.state.queue;
  if (cur && cur.version != null && q.version != null && q.version < cur.version) return false; // устаревший ответ не затирает свежую очередь
  store.setQueue(q);
  queueSig = queueSignature(q);
  updateQueueNav();
  const v = stack[stack.length - 1];
  if (v && v.view === QUEUE_VIEW) renderQueueView();
  if (queuePanelIsOpen()) renderQueuePanel();
  return true;
}
let queueFetching = false,
  queueFetchAgain = false;
export async function refreshQueue() {
  /* В /api/state очередь компактная (без списка), полный список берём здесь. */
  if (!store.state.connected) return;
  if (queueFetching) {
    queueFetchAgain = true;
    return;
  }
  queueFetching = true;
  try {
    for (let attempt = 0; attempt < 3; attempt++) {
      queueFetchAgain = false;
      const r = await api("/api/queue");
      if (!store.state.connected) break;
      /* Пока шёл запрос, версия могла уйти вперёд: устаревший ответ
         отбрасываем и перезапрашиваем, чтобы не откатить страницу назад. */
      const stale = r.queue ? !applyQueue(r.queue) : false;
      if (!queueFetchAgain && !stale) break;
    }
  } catch (e) {
    /* не критично: попробуем при следующем изменении состояния */
  } finally {
    queueFetching = false;
  }
}
export async function queueApi(body) {
  const r = await api("/api/queue", body, 45000);
  if (r.queue) applyQueue(r.queue);
  return r;
}
let queueAddBusy = false,
  queueAddListBusy = false;
export async function queueAdd(items, position) {
  if (queueAddBusy) return;
  const list = (items || []).filter((item) => item && (item.uuid || item.track));
  if (!list.length) return;
  queueAddBusy = true;
  try {
    const r = await queueApi({ action: "add", items: list, position });
    if (!r.ok) return toast("Не удалось добавить в очередь");
    if (position === "next") {
      const prefix = queueState().owner ? "Играют следующими: " : "В очередь (следующими): ";
      toast(
        list.length > 1
          ? `${prefix + list.length} ${plural(list.length, "трек", "трека", "треков")}`
          : (queueState().owner ? "Играет следующим: " : "В очередь (следующим): ") + (list[0].name || "трек"),
      );
    } else {
      toast(`В очередь: ${list.length} ${plural(list.length, "трек", "трека", "треков")}`);
    }
  } catch (e) {
    toast(e.message);
  } finally {
    queueAddBusy = false;
  }
}
export async function queueAddList(uri, position) {
  if (!uri || queueAddListBusy) return;
  queueAddListBusy = true;
  try {
    toast("Добавляю в очередь…");
    const r = await queueApi({ action: "add_list", uri, position });
    if (!r.ok) return toast("Не удалось добавить в очередь");
    const active = queueState().owner;
    toast(
      position === "next"
        ? active
          ? "Добавлено следующими"
          : "Добавлено в очередь (следующими)"
        : "Добавлено в очередь",
    );
  } catch (e) {
    toast(e.message);
  } finally {
    queueAddListBusy = false;
  }
}
let queueRandomBusy = false;
async function queueRandom() {
  if (queueRandomBusy) return;
  queueRandomBusy = true;
  try {
    toast("Добавляю медиатеку вперемешку…");
    const r = await queueApi({ action: "add_random" });
    if (!r.ok || !r.added) return toast("Не удалось добавить медиатеку");
    toast(`В очередь вперемешку: ${r.added} ${plural(r.added, "трек", "трека", "треков")}`);
  } catch (e) {
    toast(e.message);
  } finally {
    queueRandomBusy = false;
  }
}
async function queuePlay(index) {
  try {
    const r = await queueApi({ action: "play", index });
    if (!r.ok || !r.added) toast("Не удалось запустить очередь");
  } catch (e) {
    toast(e.message);
  }
}
/* ---- Undo для действий с очередью ---- */
let lastQueueUndo = null;
function offerQueueUndo(msg, snapshot) {
  if (!snapshot) {
    toast(msg);
    return;
  }
  lastQueueUndo = snapshot;
  toast(msg, { label: "Отменить", onAction: undoQueue });
}
async function ensureQueueItems() {
  if (Array.isArray(queueState().items)) return true;
  await refreshQueue();
  return Array.isArray(queueState().items);
}
async function undoQueue() {
  const snap = lastQueueUndo;
  lastQueueUndo = null;
  if (!snap) return;
  try {
    const r = await queueApi({ action: "restore", snapshot: snap });
    toast(r.ok ? "Очередь восстановлена" : "Не удалось восстановить очередь");
  } catch (e) {
    toast(e.message);
  }
}
async function queueRemove(id) {
  if (!(await ensureQueueItems())) return toast("Очередь ещё загружается");
  const item = (queueState().items || []).find((it) => String(it.id) === String(id));
  const snap = queueSnapshotForUndo(queueState());
  try {
    const r = await queueApi({ action: "remove", id });
    if (r.ok) offerQueueUndo(item ? `Убрано: ${item.name || "трек"}` : "Убрано из очереди", snap);
  } catch (e) {
    toast(e.message);
  }
}
async function queueClear() {
  if (!queueState().count) return;
  if (!(await ensureQueueItems())) return toast("Очередь ещё загружается");
  const snap = queueSnapshotForUndo(queueState());
  try {
    const r = await queueApi({ action: "clear" });
    if (r.ok) offerQueueUndo("Очередь очищена", snap);
  } catch (e) {
    toast(e.message);
  }
}
async function queueClearNext() {
  const q = queueState();
  if (!q.count) return;
  if (!(await ensureQueueItems())) return toast("Очередь ещё загружается");
  const cur = queueState();
  const after = cur.pos >= 0 ? Math.max(0, cur.count - cur.pos - 1) : cur.count;
  if (!after) return toast("После текущего трека ничего нет");
  const snap = queueSnapshotForUndo(cur);
  try {
    const r = await queueApi({ action: "clear_next" });
    if (!r.ok) return toast(r.error || "Не удалось очистить следующие треки");
    const n = r.removed || after;
    offerQueueUndo(
      n === cur.count
        ? `Очередь очищена (${n} ${plural(n, "трек", "трека", "треков")})`
        : `Убрано следующих: ${n} ${plural(n, "трек", "трека", "треков")}`,
      snap,
    );
  } catch (e) {
    toast(e.message);
  }
}
async function queuePlayNext(id) {
  if (!(await ensureQueueItems())) return toast("Очередь ещё загружается");
  const item = (queueState().items || []).find((it) => String(it.id) === String(id));
  try {
    const r = await queueApi({ action: "play_next", id });
    if (r.ok) toast(`Следующим: ${item?.name || "трек"}`);
  } catch (e) {
    toast(e.message);
  }
}
async function queueMove(id, to) {
  try {
    const r = await queueApi({ action: "move", id, to });
    if (!r.ok) {
      if (r.error) toast(r.error);
      return false;
    }
    return true;
  } catch (e) {
    toast(e.message);
    return false;
  }
}
async function moveQueueItem(id, to, dir) {
  if (!(await queueMove(id, to))) return;
  /* после перестановки возвращаем фокус на ту же кнопку перемещения */
  const li = queueRowElement(id);
  if (!li) return;
  const first = dir < 0 ? ".qmove.up:not(:disabled)" : ".qmove.down:not(:disabled)";
  const other = dir < 0 ? ".qmove.down:not(:disabled)" : ".qmove.up:not(:disabled)";
  const target =
    li.querySelector(first) || li.querySelector(other) || li.querySelector(".qplay") || li.querySelector(".qname");
  if (target) target.focus();
}
function queueIndexOf(id) {
  const items = queueState().items;
  if (!Array.isArray(items)) return -1;
  const key = String(id);
  return items.findIndex((item) => String(item.id) === key);
}
function queueRowElement(id) {
  const key = String(id).replace(/[^0-9A-Za-z_-]/g, "");
  if (!key) return null;
  const sel = `li.qitem[data-id="${key}"]`;
  const primary = queuePanelIsOpen() ? $("qpanel-rows") : $("rows");
  return primary.querySelector(sel) || $("rows").querySelector(sel) || $("qpanel-rows").querySelector(sel);
}
function catalogQueueItem(track, album) {
  const al = album || catalogAlbum(track.album_key);
  const uri = al?.device ? `2#1@[05]${al.device}` : "1#1@[01]";
  return { uri, uuid: track.uuid, name: track.name, artist: track.artist || al?.artist || "", album: al?.name || "" };
}
export function catalogQueueItems(tracks, album) {
  return (tracks || []).map((track) => catalogQueueItem(track, album));
}
function showQueueItemMenu(e, item, index) {
  e.preventDefault();
  e.stopPropagation();
  const q = queueState();
  const after = q.pos >= 0 ? Math.max(0, q.count - q.pos - 1) : q.count;
  const isNext = q.pos >= 0 && index === q.pos + 1;
  const isCurrent = q.pos >= 0 && index === q.pos;
  showContextMenu(
    e.clientX,
    e.clientY,
    [
      { label: "Играть с этого трека", action: () => queuePlay(index) },
      { label: "Играть следующим", action: () => queuePlayNext(item.id), disabled: isCurrent || isNext || q.count < 2 },
      { sep: true },
      { label: "Убрать из очереди", action: () => queueRemove(item.id), danger: true },
      { label: "Очистить следующие", action: queueClearNext, danger: true, disabled: !after },
      { label: "Очистить очередь", action: queueClear, danger: true },
    ],
    e.currentTarget || document.activeElement,
  );
}
function queueRow(item, index, q) {
  const li = document.createElement("li");
  li.className = "qitem";
  li.dataset.id = String(item.id);
  li.draggable = true;
  const current = q.owner && index === q.pos;
  const row = document.createElement("div");
  row.className = `qrow${current ? " current" : ""}`;

  /* ручка drag&drop - визуальная подсказка; клавиатурная
     альтернатива - кнопки ↑/↓ ниже */
  const grip = document.createElement("span");
  grip.className = "qdrag";
  grip.setAttribute("aria-hidden", "true");
  grip.textContent = "⋮⋮";
  grip.title = "Перетащите, чтобы изменить порядок";

  const main = document.createElement("div");
  main.className = "row qmain";
  main.dataset.uuid = item.uuid || "";
  main.dataset.index = index + 1;
  main.innerHTML =
    '<span class="idx"></span>' +
    '<span class="thumb" style="' +
    artStyle(item.name) +
    '"></span>' +
    '<span class="meta">' +
    '<button type="button" class="qname" data-act="name" data-clickable="false"></button>' +
    '<button type="button" class="qartist" data-act="artist" data-clickable="false" hidden></button>' +
    "</span>" +
    '<span class="badge"></span>' +
    '<button type="button" class="rowplay qplay" data-act="play" title="Играть с этого трека">' +
    '<svg aria-hidden="true"><use href="#i-play"/></svg></button>';
  main.querySelector(".idx").textContent = index + 1;
  const thumb = main.querySelector(".thumb");
  thumb.textContent = (item.name || "♪").trim().charAt(0).toUpperCase();
  const sources = [];
  if (item.album) sources.push(coverApi({ album: item.album, artist: item.artist }));
  if (item.name) sources.push(coverApi({ song: item.name, artist: item.artist }));
  if (sources.length) {
    const img = document.createElement("img");
    img.alt = "";
    img.dataset.src = sources[0];
    if (sources[1]) img.dataset.fallback = sources[1]; // альбом → трек
    thumb.prepend(img);
    applyCover(img);
  }

  const nameBtn = /** @type {HTMLElement} */ (main.querySelector(".qname"));
  nameBtn.textContent = item.name || "(без названия)";
  const canOpenName = !!(item.uuid || item.album || item.artist);
  nameBtn.dataset.clickable = canOpenName ? "true" : "false";
  nameBtn.title = canOpenName ? "Перейти к альбому или артисту" : "";
  nameBtn.setAttribute("aria-label", `Открыть в медиатеке: ${item.name || "трек"}`);
  nameBtn.onclick = (e) =>
    openTrackTarget(e, {
      uuid: item.uuid,
      meta: { title: item.name, artist: item.artist, album: item.album },
    });

  const artistText = [item.artist, item.album].filter(Boolean).join(" · ");
  const artistBtn = /** @type {HTMLElement} */ (main.querySelector(".qartist"));
  artistBtn.textContent = artistText;
  artistBtn.hidden = !artistText;
  const canOpenArtist = !!(item.artist || item.album);
  artistBtn.dataset.clickable = canOpenArtist ? "true" : "false";
  artistBtn.title = item.artist
    ? `Перейти к дискографии: ${item.artist}`
    : item.album
      ? `Перейти к альбому: ${item.album}`
      : "";
  artistBtn.setAttribute(
    "aria-label",
    item.artist ? `Артист: ${item.artist}` : item.album ? `Альбом: ${item.album}` : "Артист",
  );
  artistBtn.onclick = (e) => {
    const src = { uuid: item.uuid, meta: { title: item.name, artist: item.artist, album: item.album } };
    if (item.artist) openTrackArtist(e, src);
    else openTrackTarget(e, src);
  };

  const playBtn = /** @type {HTMLElement} */ (main.querySelector(".qplay"));
  playBtn.setAttribute("aria-label", `Играть: ${item.name || "трек"}`);
  playBtn.onclick = (e) => {
    e.stopPropagation();
    const idx = queueIndexOf(item.id);
    if (idx >= 0) queuePlay(idx);
  };

  main.onclick = (e) => {
    const target = /** @type {HTMLElement} */ (e.target);
    if (target && typeof target.closest === "function" && target.closest("button")) return;
    const idx = queueIndexOf(item.id);
    if (idx >= 0) queuePlay(idx);
  };
  main.oncontextmenu = (e) => {
    const idx = queueIndexOf(item.id);
    showQueueItemMenu(e, item, idx >= 0 ? idx : index);
  };

  const del = document.createElement("button");
  del.type = "button";
  del.className = "qremove";
  del.dataset.act = "remove";
  del.title = "Убрать из очереди";
  del.setAttribute("aria-label", `Убрать «${item.name || "трек"}» из очереди`);
  del.innerHTML = '<svg aria-hidden="true"><use href="#i-close"/></svg>';
  del.onclick = (e) => {
    e.stopPropagation();
    queueRemove(item.id);
  };

  const moves = document.createElement("span");
  moves.className = "qmoves";
  const makeMove = (dir) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = `qmove ${dir < 0 ? "up" : "down"}`;
    b.dataset.act = dir < 0 ? "up" : "down";
    b.title = dir < 0 ? "Переместить выше" : "Переместить ниже";
    b.setAttribute("aria-label", `Переместить «${item.name || "трек"}» ${dir < 0 ? "выше" : "ниже"}`);
    b.disabled = dir < 0 ? index <= 0 : index >= q.count - 1;
    b.innerHTML = '<svg aria-hidden="true"><use href="#i-chevron"/></svg>';
    b.onclick = (e) => {
      e.stopPropagation();
      const cur = queueIndexOf(item.id);
      if (cur < 0) return;
      const to = cur + dir;
      if (to < 0 || to >= queueState().count) return;
      moveQueueItem(item.id, to, dir);
    };
    return b;
  };
  moves.append(makeMove(-1), makeMove(1));

  li.addEventListener("dragstart", (e) => {
    li.classList.add("dragging");
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData("text/plain", String(item.id));
  });
  li.addEventListener("dragend", () => li.classList.remove("dragging"));
  li.addEventListener("dragover", (e) => {
    e.preventDefault();
    e.dataTransfer.dropEffect = "move";
    li.classList.add("dragover");
  });
  li.addEventListener("dragleave", () => li.classList.remove("dragover"));
  li.addEventListener("drop", (e) => {
    e.preventDefault();
    li.classList.remove("dragover");
    const raw = e.dataTransfer.getData("text/plain");
    const id = Number(raw);
    if (raw === "" || !Number.isFinite(id)) return;
    const to = queueIndexOf(item.id);
    if (to < 0 || String(id) === String(item.id)) return;
    queueMove(id, to);
  });

  row.append(grip, main, moves, del);
  li.append(row);
  return li;
}

function queueCoverSources(item) {
  const out = [];
  if (item.album) out.push({ album: item.album, artist: item.artist });
  if (item.name) out.push({ song: item.name, artist: item.artist });
  return out;
}
export function renderQueueView(opts) {
  const q = queueState();
  const qMode = MODES[queueMode(q)] || MODES[1];
  $("view-title").textContent = "Очередь";
  $("view-count").textContent = q.count
    ? q.count +
      " " +
      plural(q.count, "трек", "трека", "треков") +
      (q.awaiting_confirm ? " · ждёт подтверждения" : q.owner ? ` · очередь играет · ${qMode[0]}` : " · не играет")
    : "";
  const acts = $("view-actions");
  acts.replaceChildren();
  if (!q.count) {
    const rnd = actBtn("+ Случайные песни", queueRandom);
    rnd.disabled = !store.state.connected;
    acts.append(rnd);
  }
  if (q.count && (!q.owner || q.awaiting_confirm) && q.pos >= 0) {
    // Очередь восстановлена после перезапуска, но R1 играет другое:
    // продолжаем со следующего трека сохранённого курсора (по кругу).
    const resume = actBtn("Продолжить", () => queuePlay((q.pos + 1) % q.count));
    resume.disabled = !store.state.connected;
    acts.append(resume);
  }
  const after = q.pos >= 0 ? Math.max(0, q.count - q.pos - 1) : q.count;
  if (after > 0) {
    const clearNextBtn = actBtn("Очистить следующие", queueClearNext, true);
    acts.append(clearNextBtn);
  }
  const playBtn = actBtn(q.pos >= 0 ? "С начала" : "Играть", () => queuePlay(0));
  playBtn.disabled = !q.count || !store.state.connected;
  const clearBtn = actBtn("Очистить", queueClear, true);
  clearBtn.disabled = !q.count;
  acts.append(playBtn, clearBtn);
  $("grid").replaceChildren();
  $("more").hidden = true;
  const rows = $("rows");
  rows.classList.remove("settings-mode");
  const wantScroll = !!opts?.scroll;
  if (!q.count) {
    rowsVirtual.set({
      items: [],
      emptyText: "Очередь пуста. Нажмите правой кнопкой на трек и выберите «Играть следующим» или «В конец очереди».",
    });
  } else if (!Array.isArray(q.items)) {
    rowsVirtual.set({ items: [], emptyText: "Загружаю очередь…" });
  } else {
    rowsVirtual.set({
      items: q.items,
      render: (item, index) => queueRow(item, index, q),
      prefetch: queueCoverSources,
    });
    markPlaying();
    if (wantScroll) rowsVirtual.scrollToIndex(q.pos);
  }
}
/* ---- очередь-панель (выдвижная справа) ---- */
export function queuePanelIsOpen() {
  const p = $("qpanel");
  return !!p && !p.hidden;
}
function setQueuePanelExpanded(open) {
  for (const id of ["btn-queue", "ov-queue"]) {
    const b = $(id);
    if (b) b.setAttribute("aria-expanded", open ? "true" : "false");
  }
}
let queuePanelOpener = null;
export function renderQueuePanel() {
  const q = queueState();
  const count = q.count || 0;
  const all = Array.isArray(q.items) ? q.items : null;
  /* В боковой панели показываем только текущий трек и то, что будет дальше. */
  const start = all && q.pos >= 0 && q.pos < all.length ? q.pos : 0;
  const items = all ? all.slice(start) : null;
  const shown = items ? items.length : count;
  $("qpanel-count").textContent = shown
    ? `${shown} ${plural(shown, "трек", "трека", "треков")}${q.owner ? " · играет" : ""}`
    : "Пусто";
  const after = q.pos >= 0 ? Math.max(0, count - q.pos - 1) : count;
  $("qpanel-clear-next").disabled = !count || !after;
  $("qpanel-clear").disabled = !count;
  if (!count) {
    qpanelVirtual.set({
      items: [],
      emptyText: "Очередь пуста. Добавьте трек правой кнопкой мыши: «Играть следующим» или «В конец очереди».",
    });
    return;
  }
  if (!items) {
    qpanelVirtual.set({ items: [], emptyText: "Загружаю очередь…" });
    return;
  }
  qpanelVirtual.set({
    items,
    render: (item, index) => queueRow(item, start + index, q),
    prefetch: queueCoverSources,
    emptyText: "Очередь пуста",
  });
  markPlaying();
}
function openQueuePanel() {
  if (queuePanelIsOpen()) return;
  closeOverlayPops();
  const active = /** @type {HTMLElement} */ (document.activeElement);
  queuePanelOpener = active && typeof active.focus === "function" ? active : null;
  const panel = $("qpanel"),
    bd = $("qpanel-backdrop");
  panel.hidden = false;
  bd.hidden = false;
  panel.setAttribute("aria-hidden", "false");
  setQueuePanelExpanded(true);
  syncTitlebarContrast();
  $("qpanel-body").scrollTop = 0;
  renderQueuePanel();
  requestAnimationFrame(() => qpanelVirtual.sync());
  if (store.state.connected && !Array.isArray(queueState().items)) refreshQueue();
  $("qpanel-close").focus({ preventScroll: true });
}
export function closeQueuePanel(restoreFocus) {
  if (!queuePanelIsOpen()) return;
  $("qpanel").hidden = true;
  $("qpanel-backdrop").hidden = true;
  $("qpanel").setAttribute("aria-hidden", "true");
  syncTitlebarContrast();
  setQueuePanelExpanded(false);
  const back = queuePanelOpener;
  queuePanelOpener = null;
  if (restoreFocus) {
    const fallback = !$("overlay").hidden ? $("ov-queue") : $("btn-queue");
    const target = back?.isConnected ? back : fallback;
    if (target) target.focus({ preventScroll: true });
  }
}
export function toggleQueuePanel() {
  if (queuePanelIsOpen()) closeQueuePanel(true);
  else openQueuePanel();
}
export function trapQueuePanelFocus(e) {
  const panel = $("qpanel");
  const items = Array.from(
    panel.querySelectorAll('button:not([disabled]), input:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])'),
  ).filter((el) => el.getClientRects().length > 0);
  if (!items.length) return;
  const first = items[0],
    last = items[items.length - 1],
    active = document.activeElement;
  if (e.shiftKey && (active === first || !panel.contains(active))) {
    e.preventDefault();
    last.focus();
  } else if (!e.shiftKey && (active === last || !panel.contains(active))) {
    e.preventDefault();
    first.focus();
  }
}
$("btn-queue").onclick = toggleQueuePanel;
$("ov-queue").onclick = toggleQueuePanel;
$("qpanel-close").onclick = () => closeQueuePanel(true);
$("qpanel-backdrop").onclick = () => closeQueuePanel(true);
$("qpanel-clear-next").onclick = () => queueClearNext();
$("qpanel-clear").onclick = () => queueClear();

export function syncQueueState(qState, activeView, linkedChanged) {
  const qSig = queueSignature(qState);
  if (qSig !== queueSig) {
    queueSig = qSig;
    updateQueueNav();
    if (!Array.isArray(qState.items)) refreshQueue();
    else if (activeView && activeView.view === QUEUE_VIEW) renderQueueView();
    if (queuePanelIsOpen()) renderQueuePanel();
  } else if (activeView && activeView.view === QUEUE_VIEW && linkedChanged) {
    renderQueueView();
  }
}
export function resyncState() {
  store.refresh();
  if (store.state.connected) refreshQueue();
}
