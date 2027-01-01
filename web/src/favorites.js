import { api } from "./api.js";
import { $ } from "./dom.js";
import { refreshHomeIfActive } from "./home.js";
import { load, stack } from "./navigation.js";
import { store } from "./state.js";
import { toast } from "./toast.js";

let favSet = new Set(); // uuid треков в «Избранном» плеера
let favAt = 0,
  favBusy = false,
  favGen = 0,
  favRefreshTimer = 0;

/* ---- избранное на плеере (плейлист 1#1@[08]) ---- */
export function updateFavButton() {
  const liked = !!(store.state.uuid && favSet.has(store.state.uuid));
  const title = liked ? "Убрать из избранного" : "Добавить в избранное";
  for (const id of ["ov-fav", "np-fav"]) {
    const b = $(id);
    if (!b) continue;
    b.setAttribute("aria-pressed", liked ? "true" : "false");
    b.querySelector("use").setAttribute("href", liked ? "#i-heart" : "#i-heart-line");
    b.disabled = !store.state.connected || !store.state.uuid || favBusy;
    b.title = title;
    b.setAttribute("aria-label", title);
  }
}
export async function loadFavourites(force) {
  if (!store.state.connected) {
    favGen++;
    favSet = new Set();
    favAt = 0;
    updateFavButton();
    return;
  }
  if (!force && Date.now() - favAt < 15000) return;
  const gen = ++favGen;
  try {
    const r = await api(`/api/favorites${force ? "?refresh=1" : ""}`);
    if (gen !== favGen || !store.state.connected) return;
    if (!r.error && Array.isArray(r.uuids)) {
      favSet = new Set(r.uuids);
      favAt = Date.now();
    }
  } catch {
    /* мост недоступен: EventSource переподключится */
  }
  if (gen === favGen) updateFavButton();
}
function reloadFavouritesView() {
  const top = stack[stack.length - 1];
  if (top && top.uri === "1#1@[08]") load(true);
}
function popFavouriteIcons() {
  for (const id of ["ov-fav", "np-fav"]) {
    const b = $(id);
    if (!b) continue;
    b.classList.remove("pop");
    void b.offsetWidth;
    b.classList.add("pop");
  }
}
export async function toggleFavouriteUuid(uuid) {
  if (!store.state.connected || !uuid || favBusy) return;
  const want = !favSet.has(uuid);
  favBusy = true;
  updateFavButton();
  try {
    const r = await api("/api/favorite", { uuid, value: want });
    if (!store.state.connected) return;
    if (!r.ok) {
      toast(want ? "Плеер не добавил трек в избранное" : "Плеер не убрал трек из избранного");
      return;
    }
    favGen++; // локальный результат свежее любого ответа в полёте
    if (Array.isArray(r.uuids) && r.uuids.length) favSet = new Set(r.uuids);
    if (want) favSet.add(uuid);
    else favSet.delete(uuid);
    favAt = Date.now();
    if (want) popFavouriteIcons();
    toast(want ? "Добавлено в избранное" : "Убрано из избранного");
    reloadFavouritesView();
    refreshHomeIfActive(300);
    clearTimeout(favRefreshTimer);
    favRefreshTimer = setTimeout(() => {
      if (!store.state.connected) return;
      loadFavourites(true);
      reloadFavouritesView(); // плеер сохраняет плейлист чуть позже
      refreshHomeIfActive(0);
    }, 1200);
  } catch (e) {
    toast(e.message);
  } finally {
    favBusy = false;
    updateFavButton();
  }
}
async function toggleFavourite() {
  if (store.state.uuid) await toggleFavouriteUuid(store.state.uuid);
}
$("ov-fav").onclick = toggleFavourite;
$("np-fav").onclick = toggleFavourite;

export function resetFavourites() {
  favSet = new Set();
  favAt = 0;
  favGen++;
}
export function isFavourite(uuid) {
  return !!uuid && favSet.has(uuid);
}
