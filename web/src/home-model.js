import { normText } from "./format.js";

/* Чистая логика подборки на «Главной»: фильтр жанра/артистов и подписи. */

export const HOME_FILTER_KEY = "hiby_home_filter_v1";

export function normHomeFilter(raw) {
  const out = { genre: "", artists: [] };
  if (!raw || typeof raw !== "object") return out;
  if (typeof raw.genre === "string" && raw.genre.trim()) {
    out.genre = raw.genre.trim();
    return out; // жанр и артисты взаимоисключающие
  }
  if (Array.isArray(raw.artists)) {
    const seen = new Set();
    for (const it of raw.artists) {
      if (!it || typeof it !== "object") continue;
      const key = String(it.key || ""),
        name = String(it.name || "").trim();
      if (!key || !name || seen.has(key)) continue;
      seen.add(key);
      out.artists.push({ key, name });
    }
  }
  return out;
}

export function cloneHomeFilter(f) {
  const x = f || { genre: "", artists: [] };
  return { genre: x.genre || "", artists: (x.artists || []).map((a) => ({ key: a.key, name: a.name })) };
}

export function homeFilterActive(f) {
  const x = f || { genre: "", artists: [] };
  return !!(x.genre || x.artists?.length);
}

/* Если медиатека изменилась, убираем из сохранённого фильтра то, чего в ней
   больше нет. Пустой список жанров/артистов не считаем доказательством:
   каталог мог собраться без этих данных. */
export function reconcileHomeFilter(filter, data) {
  if (!data) return { filter, changed: false };
  const next = cloneHomeFilter(filter);
  let changed = false;
  if (next.genre && Array.isArray(data.genres) && data.genres.length) {
    const hit = data.genres.find((g) => normText(g.name) === normText(next.genre));
    if (hit) {
      if (hit.name !== next.genre) {
        next.genre = hit.name;
        changed = true;
      }
    } else {
      next.genre = "";
      changed = true;
    }
  }
  if (next.artists.length && Array.isArray(data.artists) && data.artists.length) {
    const byKey = new Map(data.artists.map((a) => [a.key, a]));
    const kept = [];
    for (const a of next.artists) {
      const hit = byKey.get(a.key);
      if (!hit) {
        changed = true;
        continue;
      }
      if (hit.name !== a.name) changed = true;
      kept.push({ key: hit.key, name: hit.name });
    }
    if (kept.length !== next.artists.length) changed = true;
    next.artists = kept;
  }
  return { filter: next, changed };
}

export function homeListDesc(list, emptyText) {
  if (!list) return "Загружаю…";
  if (list.error) return "Нет данных";
  const items = list.items || [];
  if (!items.length) return emptyText;
  const names = items
    .slice(0, 2)
    .map((it) => it.name)
    .filter(Boolean);
  if (!names.length) return emptyText;
  const rest = Math.max(0, (list.size || items.length) - names.length);
  return names.join(" · ") + (rest > 0 ? ` · и ещё ${rest}` : "");
}

export function homePlayErrorForFilter(f) {
  if (f.genre) return "Не удалось включить жанр вперемешку";
  if (f.artists.length) return "Не удалось включить артистов вперемешку";
  return "Не удалось включить все треки вперемешку";
}

export function homePlayOkForFilter(f) {
  if (f.genre) return `Жанр ${f.genre} - вперемешку`;
  if (f.artists.length) {
    return `${f.artists.length === 1 ? `Треки артиста ${f.artists[0].name}` : "Треки выбранных артистов"} - вперемешку`;
  }
  return "Вся медиатека - вперемешку";
}
