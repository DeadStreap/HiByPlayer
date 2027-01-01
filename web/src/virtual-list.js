import { prefetchCoverObjects } from "./covers.js";
import { prefs } from "./prefs.js";

let markPlayingHook = null;
export function setMarkPlayingHook(fn) {
  markPlayingHook = fn;
}

/* ======================================================= виртуализация строк */
/* Длинные списки (песни, треки альбома, файлы, очередь) держат в DOM только
   видимое окно + небольшой запас; сверху и снизу - распорки-отступы. */
export function createVirtualList(el, opts) {
  opts = opts || {};
  const state = {
    items: [],
    render: null,
    emptyText: "",
    prefetch: null,
    start: -1,
    end: -1,
    itemH: 0,
  };
  let pendingBuild = 0,
    pendingMeasure = false;

  function getScroller() {
    if (opts.getScroller) return opts.getScroller() || document.scrollingElement;
    return el.closest(".content") || document.scrollingElement;
  }
  function isDocScroller(sc) {
    return sc === document.scrollingElement || sc === document.documentElement || sc === document.body;
  }
  function estimateH() {
    if (state.itemH > 0) return state.itemH;
    if (opts.itemHeight) {
      const h = opts.itemHeight();
      if (h > 0) return h;
    }
    return prefs.compact ? 44 : 59;
  }
  function metrics() {
    const sc = getScroller();
    const doc = isDocScroller(sc);
    const scrollTop = doc ? window.scrollY || document.documentElement.scrollTop || 0 : sc.scrollTop;
    const viewH = doc ? window.innerHeight : sc.clientHeight;
    const scTop = doc ? 0 : sc.getBoundingClientRect().top;
    const elTop = el.getBoundingClientRect().top;
    return { sc, doc, scrollTop, viewH, offset: elTop - scTop + scrollTop };
  }
  function computeRange() {
    const n = state.items.length;
    if (!n) return [0, 0];
    const h = estimateH();
    const { scrollTop, viewH, offset } = metrics();
    const overscan = opts.overscan != null ? opts.overscan : 6;
    const rel = scrollTop - offset;
    let start = Math.floor(rel / h) - overscan;
    let end = Math.ceil((rel + viewH) / h) + overscan;
    start = Math.max(0, Math.min(n, start));
    end = Math.max(start, Math.min(n, end));
    return [start, end];
  }
  function spacer(height) {
    const li = document.createElement("li");
    li.className = "vspace";
    li.setAttribute("aria-hidden", "true");
    li.style.height = `${Math.max(0, height)}px`;
    return li;
  }
  function captureFocus() {
    const active = /** @type {HTMLElement} */ (document.activeElement);
    if (!active || !el.contains(active) || typeof active.closest !== "function") return null;
    const li = /** @type {HTMLElement} */ (active.closest("li[data-vi]"));
    if (!li) return null;
    const act = active.dataset?.act ? active.dataset.act : "";
    const cls = active.classList?.contains("row") ? "row" : "";
    return {
      id: li.dataset?.id ? li.dataset.id : null,
      vi: li.dataset.vi,
      act,
      cls,
    };
  }
  function restoreFocus(saved) {
    if (!saved) return;
    let li = null;
    if (saved.id != null) {
      for (const node of el.children) {
        if (node.dataset && node.dataset.id === saved.id) {
          li = node;
          break;
        }
      }
    }
    if (!li && saved.vi != null && el.children.length) {
      for (const node of el.children) {
        if (node.dataset && node.dataset.vi === saved.vi) {
          li = node;
          break;
        }
      }
    }
    if (!li) return;
    let target = null;
    if (saved.act) target = li.querySelector(`[data-act="${saved.act}"]`);
    if (!target && saved.cls) target = li.querySelector(`.${saved.cls}`);
    if (!target || target.disabled) {
      const buttons = Array.from(li.querySelectorAll("button:not(:disabled)"));
      target = (saved.act && buttons.find((b) => b.dataset.act === saved.act)) || buttons[0] || null;
    }
    if (target) target.focus({ preventScroll: true });
  }
  function measureAndAdjust() {
    const li = el.querySelector("li[data-vi]");
    if (!li) return;
    if (li.getClientRects().length === 0) return; // контейнер скрыт
    const oldH = state.itemH;
    const h = li.getBoundingClientRect().height;
    if (!(h > 8) || (oldH > 0 && Math.abs(h - oldH) <= 0.6)) return;
    state.itemH = h;
    if (oldH > 0 && state.start > 0) {
      // распорка сверху изменилась - компенсируем прокрутку
      const { sc, doc } = metrics();
      const delta = (h - oldH) * state.start;
      if (doc) window.scrollBy(0, delta);
      else sc.scrollTop += delta;
    }
    scheduleRebuild();
  }
  function runPrefetch(end) {
    if (!state.prefetch) return;
    const n = state.items.length,
      objs = [];
    for (let i = end; i < Math.min(n, end + 8); i++) {
      try {
        const p = state.prefetch(state.items[i], i);
        if (Array.isArray(p)) {
          for (const x of p) if (x) objs.push(x);
        } else if (p) objs.push(p);
      } catch {
        /* префетч не критичен */
      }
    }
    if (objs.length) prefetchCoverObjects(objs);
  }
  function showEmpty() {
    el.replaceChildren();
    if (state.emptyText) {
      const li = document.createElement("li");
      li.className = "empty";
      li.textContent = state.emptyText;
      el.append(li);
    }
    state.start = state.end = 0;
  }
  function build(force) {
    const n = state.items.length;
    if (!state.render) {
      if (!n) showEmpty();
      else el.replaceChildren();
      if (n) state.start = state.end = -1;
      return false;
    }
    if (!n) {
      showEmpty();
      return true;
    }
    if (el.getClientRects().length === 0 && !force) return false;
    const [start, end] = computeRange();
    if (!force && start === state.start && end === state.end) return false;
    state.start = start;
    state.end = end;
    const h = estimateH();
    const saved = captureFocus();
    const frag = document.createDocumentFragment();
    /* При прокрутке переиспользуем уже созданные строки: иначе на каждом
       тике обложки пересоздавались и мигали буквами вместо картинок. */
    const reuse = new Map();
    if (!force) {
      for (const node of el.children) {
        if (node.dataset && node.dataset.vi != null) reuse.set(node.dataset.vi, node);
      }
    }
    if (start > 0) frag.append(spacer(start * h));
    for (let i = start; i < end; i++) {
      let node = reuse.get(String(i)) || null;
      if (node) reuse.delete(String(i));
      else {
        try {
          node = state.render(state.items[i], i);
        } catch (e) {
          console.error(e);
        }
        if (!node) continue;
        node.dataset.vi = String(i);
      }
      frag.append(node);
    }
    if (end < n) frag.append(spacer((n - end) * h));
    el.replaceChildren(frag);
    if (markPlayingHook) markPlayingHook();
    restoreFocus(saved);
    measureAndAdjust();
    runPrefetch(end);
    return true;
  }
  function scheduleRebuild() {
    if (pendingBuild) return;
    pendingBuild = requestAnimationFrame(() => {
      pendingBuild = 0;
      build(true);
    });
  }
  const api = {
    el,
    set(cfg) {
      cfg = cfg || {};
      state.items = Array.isArray(cfg.items) ? cfg.items : [];
      state.render = cfg.render || null;
      state.emptyText = cfg.emptyText != null ? cfg.emptyText : "Список пуст";
      state.prefetch = cfg.prefetch || null;
      state.start = state.end = -1;
      build(true);
    },
    clear() {
      state.items = [];
      state.render = null;
      state.start = state.end = -1;
      el.replaceChildren();
    },
    sync() {
      if (!state.render) return;
      if (el.getClientRects().length === 0) return;
      build(false);
    },
    rebuild() {
      build(true);
    },
    refresh() {
      // DOM может управляться вручную (настройки, пустой экран):
      // виртуализированный список в этом случае не трогаем
      if (!state.render) {
        state.itemH = 0;
        state.start = state.end = -1;
        return;
      }
      // плотность/масштаб могли измениться: перемеряем высоту строки
      const li = el.querySelector("li[data-vi]");
      if (li?.getClientRects().length) {
        const h = li.getBoundingClientRect().height;
        state.itemH = h > 8 ? h : 0;
      } else {
        state.itemH = 0;
      }
      state.start = state.end = -1;
      build(true);
    },
    scrollToIndex(index, align) {
      const n = state.items.length;
      if (!(index >= 0) || index >= n) return;
      const h = estimateH();
      const { sc, doc, viewH, offset } = metrics();
      let top = offset + index * h - viewH / 2 + h / 2;
      if (align === "start") top = offset + index * h - 8;
      top = Math.max(0, top);
      if (doc) window.scrollTo({ top, behavior: "smooth" });
      else sc.scrollTo({ top, behavior: "smooth" });
    },
    range() {
      return [state.start, state.end];
    },
    itemHeight() {
      return estimateH();
    },
  };
  return api;
}

const virtualLists = [];
export function registerVirtualList(v) {
  virtualLists.push(v);
  return v;
}
export function refreshAllVirtualLists() {
  for (const v of virtualLists) {
    if (v.el?.isConnected) v.refresh();
  }
}
let virtualTickRaf = 0;
export function scheduleVirtualTick() {
  if (virtualTickRaf) return;
  virtualTickRaf = requestAnimationFrame(() => {
    virtualTickRaf = 0;
    for (const v of virtualLists) {
      if (v.el?.isConnected) v.sync();
    }
  });
}
