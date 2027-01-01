import { withToken } from "./api.js";

/* ======================================================= обложки из сети */
/* Плеер отдаёт обложку только играющего трека; остальное мост добирает из
   кеша / локальной папки / iTunes / Deezer. Загружаем лениво: обложки,
   попавшие в область экрана (+320px запас), через очередь не более трёх
   параллельно; промах → плитка-градиент остаётся. */
export const coverApi = (p) =>
  withToken(`/api/album-cover?${new URLSearchParams(Object.entries(p).filter(([, v]) => v))}`);
export function albumFromUri(uri) {
  const m = /@\[05\]([^[\]#]*)$/.exec(uri);
  return m ? m[1] : "";
}
export function artistFromUri(uri) {
  const m = /@\[03\]([^@[\]]*)@/.exec(uri);
  return m ? m[1] : "";
}
let coverObserver = null,
  coverQueue = [],
  coverActive = 0,
  coverRev = 0;
export const searchCoverCache = new Map(); // uri списка → первая песня для обложки
let coverServerRev = 0; // ревизия кеша обложек с сервера
let coverRefreshTimer = 0;
const coverImgs = new Set();
/* Уже найденные URL обложек (исходный адрес → рабочий с cv=...). Нужны, чтобы
   виртуализированные строки при прокрутке сразу получали картинку из памяти,
   а не показывали букву, пока идёт повторный запрос. */
const coverResolved = new Map();
function rememberCover(base, url) {
  if (!base || !url) return;
  if (!coverResolved.has(base) && coverResolved.size >= 1200) {
    let drop = 200;
    for (const key of coverResolved.keys()) {
      coverResolved.delete(key);
      if (--drop <= 0) break;
    }
  }
  coverResolved.set(base, url);
}
function showCachedCover(img, sources) {
  for (const base of sources) {
    const url = coverResolved.get(base);
    if (!url) continue;
    img.src = url;
    img.classList.add("loaded");
    return true;
  }
  return false;
}
/* префетч обложек за пределами окна: виртуализированные строки ещё не в DOM,
   поэтому прогреваем следующие за окном картинки в ограниченной очереди */
let prefetchGen = 0,
  prefetchActive = 0,
  prefetchQueue = [];
const prefetchSeen = new Set();
function initCoverObserver() {
  if (coverObserver || typeof IntersectionObserver !== "function") return;
  coverObserver = new IntersectionObserver(
    (entries) => {
      for (const en of entries)
        if (en.isIntersecting) {
          coverObserver.unobserve(en.target);
          queueCover(en.target);
        }
    },
    { rootMargin: "640px" },
  );
}
export function coverUrl(url) {
  if (!url) return url;
  const v = `${coverServerRev}.${coverRev}`;
  if (/([?&])cv=/.test(url)) return url.replace(/([?&])cv=[^&]*/, `$1cv=${v}`);
  return `${url + (url.includes("?") ? "&" : "?")}cv=${v}`;
}
export function resetCoverPrefetch() {
  prefetchGen++;
  prefetchQueue = [];
  prefetchSeen.clear();
}
export function prefetchCoverObjects(objs) {
  const urls = [];
  for (const o of objs || []) {
    if (!o) continue;
    if (typeof o === "string") urls.push(o);
    else urls.push(coverApi(o));
  }
  prefetchCoverUrls(urls);
}
function prefetchCoverUrls(urls) {
  const gen = prefetchGen;
  let queued = 0;
  for (const raw of urls || []) {
    if (!raw) continue;
    const url = coverUrl(raw);
    if (prefetchSeen.has(url)) continue;
    if (prefetchSeen.size > 800) prefetchSeen.clear();
    prefetchSeen.add(url);
    prefetchQueue.push({ url, base: raw, gen });
    if (++queued >= 14 || prefetchQueue.length >= 60) break;
  }
  if (prefetchQueue.length > 60) prefetchQueue.splice(0, prefetchQueue.length - 60);
  pumpCoverPrefetch();
}
function pumpCoverPrefetch() {
  while (prefetchActive < 4 && prefetchQueue.length) {
    const job = prefetchQueue.shift();
    if (job.gen !== prefetchGen) continue;
    prefetchActive++;
    const img = new Image();
    const done = () => {
      prefetchActive--;
      pumpCoverPrefetch();
    };
    img.onload = () => {
      if (job.gen === prefetchGen) rememberCover(job.base, job.url);
      done();
    };
    img.onerror = done;
    img.src = job.url;
  }
}
export function initCoverRevision(v) {
  if (typeof v === "number") coverServerRev = v;
}
export function syncCoverRevision(v) {
  if (typeof v !== "number" || v === coverServerRev) return false;
  coverServerRev = v;
  prefetchGen++;
  coverResolved.clear();
  prefetchQueue = [];
  prefetchSeen.clear();
  refreshCovers();
  return true;
}
function pruneCoverImgs() {
  for (const img of coverImgs) {
    if (!img.isConnected) {
      if (coverObserver) coverObserver.unobserve(img);
      coverImgs.delete(img);
    }
  }
}
export function applyCover(img) {
  /* img.dataset.src / fallback уже заданы; храним базовые URL без версии,
     версию добавляем при загрузке, чтобы обновлять картинки без пересборки. */
  const sources = [];
  if (img.dataset.src) sources.push(img.dataset.src);
  if (img.dataset.fallback) sources.push(img.dataset.fallback);
  if (!sources.length) return;
  img._coverSources = sources;
  img._coverToken = (img._coverToken || 0) + 1;
  if (coverImgs.size > 400) pruneCoverImgs();
  coverImgs.add(img);
  if (showCachedCover(img, sources)) return;
  initCoverObserver();
  if (coverObserver) coverObserver.observe(img);
  else queueCover(img);
}
function queueCover(img) {
  if (!img._coverSources?.length) return;
  img._coverToken = (img._coverToken || 0) + 1;
  /* не копим дубли одной картинки в очереди - заменяем старое задание */
  if (coverQueue.length) coverQueue = coverQueue.filter((job) => job.img !== img);
  coverQueue.push({ img, token: img._coverToken });
  pumpCovers();
}
function pumpCovers() {
  const done = () => {
    coverActive--;
    pumpCovers();
  };
  while (coverActive < 3 && coverQueue.length) {
    const job = coverQueue.shift();
    const img = job.img;
    if (!img.isConnected) {
      coverImgs.delete(img);
      continue;
    }
    if (job.token !== img._coverToken) continue; // задание устарело
    coverActive++;
    const sources = img._coverSources || [];
    let idx = 0;
    const next = () => {
      if (job.token !== img._coverToken) {
        done();
        return;
      }
      if (idx >= sources.length) {
        // обложки нет: не оставляем старую (чужую/устаревшую) картинку
        img.classList.remove("loaded");
        img.removeAttribute("src");
        done();
        return;
      }
      const base = sources[idx++];
      const url = coverUrl(base);
      const probe = new Image();
      probe.onload = () => {
        if (job.token !== img._coverToken) {
          done();
          return;
        }
        rememberCover(base, url);
        img.src = url;
        img.classList.add("loaded");
        done();
      };
      probe.onerror = next; // например, альбом → трек
      probe.src = url;
    };
    next();
  }
}
function scanCovers() {
  coverRefreshTimer = 0;
  const vh = innerHeight,
    vw = innerWidth;
  for (const img of Array.from(coverImgs)) {
    if (!img.isConnected) {
      if (coverObserver) coverObserver.unobserve(img);
      coverImgs.delete(img);
      continue;
    }
    img._coverToken = (img._coverToken || 0) + 1; // отменяем старую загрузку
    const r = img.getBoundingClientRect();
    const near = r.width > 0 && r.bottom >= -320 && r.top <= vh + 320 && r.right >= 0 && r.left <= vw;
    if (!coverObserver || near) queueCover(img);
    else {
      coverObserver.unobserve(img);
      coverObserver.observe(img);
    }
  }
  coverQueue = coverQueue.filter(
    (job) => job.img.isConnected && coverImgs.has(job.img) && job.token === job.img._coverToken,
  );
}
export function refreshCovers() {
  /* Пришла новая обложка с плеера (или сменился трек / ревизия кеша на
     сервере): перезапрашиваем картинки с новой версией URL. Серия сигналов
     подряд сворачивается в один перезапрос. */
  coverRev++;
  prefetchGen++;
  coverResolved.clear();
  prefetchQueue = [];
  prefetchSeen.clear();
  if (coverRefreshTimer) return;
  coverRefreshTimer = setTimeout(scanCovers, 120);
}
