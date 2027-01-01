import { api, withToken } from "./api.js";

/* ======================================================= SSE-store
   Единственный источник снапшота состояния моста и статуса SSE.
   Модуль не зависит от DOM: подписки получают (next, prev), а частые
   обновления в одном тике сворачиваются в один вызов через microtask. */

export function parseStateEvent(data) {
  try {
    const value = JSON.parse(data);
    return value && typeof value === "object" && !Array.isArray(value) ? value : null;
  } catch {
    return null;
  }
}

export function mergeSnapshot(prev, next) {
  /* /api/state присылает очередь без списка треков; если версия та же,
     оставляем уже загруженный полный список, чтобы страница не мигала. */
  if (prev?.queue && Array.isArray(prev.queue.items) && next?.queue && next.queue.version === prev.queue.version) {
    return { ...next, queue: { ...next.queue, items: prev.queue.items } };
  }
  return next;
}

export function createSseStore(options = {}) {
  const fetchState = options.fetchState || (() => api("/api/state"));
  const eventUrl = options.eventUrl || (() => withToken("/api/events"));
  const EventSourceImpl = options.EventSourceImpl || globalThis.EventSource;
  const schedule = options.schedule || queueMicrotask;

  let state = {};
  let bridgeUp = true;
  let source = null;
  let pending = null;
  let pendingPrev = null;
  let flushQueued = false;
  const stateListeners = new Set();
  const bridgeListeners = new Set();

  function flushState() {
    flushQueued = false;
    const next = pending;
    const prev = pendingPrev;
    pending = null;
    pendingPrev = null;
    if (!next) return;
    for (const fn of stateListeners) fn(next, prev);
  }

  const store = {
    get state() {
      return state;
    },
    get bridgeUp() {
      return bridgeUp;
    },
    subscribe(fn) {
      stateListeners.add(fn);
      return () => stateListeners.delete(fn);
    },
    onBridgeChange(fn) {
      bridgeListeners.add(fn);
      return () => bridgeListeners.delete(fn);
    },
    setState(next) {
      if (!next || typeof next !== "object" || Array.isArray(next)) return state;
      const prev = state;
      state = mergeSnapshot(prev, next);
      if (!pending) pendingPrev = prev;
      pending = state;
      if (!flushQueued) {
        flushQueued = true;
        schedule(flushState);
      }
      return state;
    },
    setQueue(queue) {
      state = { ...state, queue };
      return state;
    },
    refresh() {
      return fetchState()
        .then((next) => store.setState(next))
        .catch(() => {});
    },
    connect() {
      if (source) return source;
      const es = new EventSourceImpl(eventUrl());
      source = es;
      es.addEventListener("state", (e) => {
        const next = parseStateEvent(e.data);
        if (next) store.setState(next);
      });
      es.onopen = () => {
        const wasDown = !bridgeUp;
        bridgeUp = true;
        for (const fn of bridgeListeners) fn(true, wasDown);
      };
      es.onerror = () => {
        if (!bridgeUp) return;
        bridgeUp = false;
        for (const fn of bridgeListeners) fn(false, false);
      };
      return es;
    },
    close() {
      if (!source) return;
      source.close();
      source = null;
    },
  };
  return store;
}
