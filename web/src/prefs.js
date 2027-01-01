import { accentVarsFor, hexToRgb, paintAccentVars, rgbToHsl } from "./color.js";
import { $ } from "./dom.js";

/* ======================================================= вид: тема, акцент, масштаб */
export const PREFS_KEY = "hiby_prefs_v1";
export const ACCENT_PRESETS = [
  { id: "blue", name: "Синий", light: "#0066d6", dark: "#0a84ff" },
  { id: "violet", name: "Фиолетовый", light: "#6e4bd8", dark: "#9b7bff" },
  { id: "pink", name: "Розовый", light: "#d6337a", dark: "#ff6aa8" },
  { id: "red", name: "Красный", light: "#d92d36", dark: "#ff6369" },
  { id: "orange", name: "Оранжевый", light: "#c65a00", dark: "#ff9f40" },
  { id: "green", name: "Зелёный", light: "#1a8a4a", dark: "#32d583" },
  { id: "teal", name: "Бирюзовый", light: "#0b7f86", dark: "#2dd4bf" },
  { id: "yellow", name: "Жёлтый", light: "#8a6a00", dark: "#f5c542" },
];
export const OVERLAY_LAYOUTS = [
  { id: "center", name: "Центр", mini: "mini-center" },
  { id: "side", name: "Бок о бок", mini: "mini-side" },
  { id: "cover", name: "Обложка", mini: "mini-cover" },
  { id: "card", name: "Карточка", mini: "mini-card" },
];
export const OVERLAY_BGS = [
  { id: "ambient", name: "Эмбиент", mini: "mini-ambient" },
  { id: "blur", name: "Блюр", mini: "mini-blur" },
  { id: "cover", name: "Обложка", mini: "mini-bg-cover" },
  { id: "dark", name: "Тёмный", mini: "mini-bg-dark" },
];
export const PREF_DEFAULTS = {
  theme: "system",
  accent: "auto",
  textScale: 100,
  layout: "center",
  bg: "ambient",
  compact: false,
  onboarded: false,
};
export const THEMES = [
  { id: "system", name: "Системная" },
  { id: "light", name: "Светлая" },
  { id: "dark", name: "Тёмная" },
];
/** @type {any} */
export const darkQuery =
  typeof window !== "undefined" && typeof window.matchMedia === "function"
    ? window.matchMedia("(prefers-color-scheme: dark)")
    : { matches: false };

export function loadPrefs() {
  /** @type {Record<string, any>} */
  let raw = {};
  try {
    raw = JSON.parse(localStorage.getItem(PREFS_KEY) || "{}") || {};
  } catch {
    raw = {};
  }
  const p = Object.assign({}, PREF_DEFAULTS);
  if (raw && typeof raw === "object") {
    if (THEMES.some((t) => t.id === raw.theme)) p.theme = raw.theme;
    if (raw.accent === "auto" || ACCENT_PRESETS.some((a) => a.id === raw.accent)) p.accent = raw.accent;
    const ts = +raw.textScale;
    if (ts >= 90 && ts <= 120) p.textScale = Math.round(ts / 5) * 5;
    if (OVERLAY_LAYOUTS.some((l) => l.id === raw.layout)) p.layout = raw.layout;
    if (OVERLAY_BGS.some((b) => b.id === raw.bg)) p.bg = raw.bg;
    if (typeof raw.compact === "boolean") p.compact = raw.compact;
    if (typeof raw.onboarded === "boolean") p.onboarded = raw.onboarded;
  }
  return p;
}
export const prefs = loadPrefs();
let coverAccent = null; // { h, s } из текущей обложки или null

export function savePrefs() {
  try {
    localStorage.setItem(PREFS_KEY, JSON.stringify(prefs));
  } catch {
    /* приватный режим */
  }
}
export function resolvedTheme() {
  if (prefs.theme === "light" || prefs.theme === "dark") return prefs.theme;
  return darkQuery.matches ? "dark" : "light";
}

function resolveAccentBase() {
  if (prefs.accent === "auto") {
    if (!coverAccent) return null;
    return {
      hLight: coverAccent.h,
      sLight: coverAccent.s,
      lLight: 0.44,
      hDark: coverAccent.h,
      sDark: coverAccent.s,
      lDark: 0.66,
    };
  }
  const p = ACCENT_PRESETS.find((x) => x.id === prefs.accent);
  if (!p) return null;
  const [hl, sl, ll] = rgbToHsl.apply(null, hexToRgb(p.light));
  const [hd, sd, ld] = rgbToHsl.apply(null, hexToRgb(p.dark));
  return { hLight: hl, sLight: sl, lLight: ll, hDark: hd, sDark: sd, lDark: ld };
}
export function applyAccent() {
  const base = resolveAccentBase();
  paintAccentVars(document.documentElement, base ? accentVarsFor(base, resolvedTheme()) : null);
  const ov = $("overlay");
  if (ov) {
    const darkBg = prefs.bg === "cover" || prefs.bg === "dark";
    paintAccentVars(ov, base && darkBg ? accentVarsFor(base, "dark") : null);
  }
}
export function setCoverAccent(acc) {
  const same = (!acc && !coverAccent) || (acc && coverAccent && acc.h === coverAccent.h && acc.s === coverAccent.s);
  coverAccent = acc;
  if (!same && prefs.accent === "auto") applyAccent();
}

/* --- акцент из обложки: доминирующий насыщенный оттенок, без внешних библиотек --- */
const accentCache = new Map();
export function extractCoverAccent(url, img) {
  let acc = accentCache.has(url) ? accentCache.get(url) : undefined;
  if (acc === undefined) {
    acc = null;
    try {
      const size = 40,
        cv = document.createElement("canvas");
      cv.width = cv.height = size;
      const ctx = cv.getContext("2d", { willReadFrequently: true });
      if (ctx) {
        ctx.drawImage(img, 0, 0, size, size);
        const px = ctx.getImageData(0, 0, size, size).data;
        const BINS = 24;
        const w = new Array(BINS).fill(0);
        const sum = Array.from({ length: BINS }, () => [0, 0, 0, 0]);
        for (let i = 0; i < px.length; i += 4) {
          if (px[i + 3] < 128) continue;
          const r = px[i],
            g = px[i + 1],
            b = px[i + 2];
          const mx = Math.max(r, g, b),
            mn = Math.min(r, g, b),
            c = mx - mn;
          if (c < 24) continue;
          const sat = c / (mx || 1);
          const lum = (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255;
          if (sat < 0.22 || lum < 0.07 || lum > 0.95) continue;
          let h;
          if (mx === r) h = ((g - b) / c + 6) % 6;
          else if (mx === g) h = (b - r) / c + 2;
          else h = (r - g) / c + 4;
          h *= 60;
          const bin = Math.min(BINS - 1, Math.floor(h / (360 / BINS)));
          const weight = sat * sat * (1 - Math.abs(lum - 0.5));
          w[bin] += weight;
          const s = sum[bin];
          s[0] += r * weight;
          s[1] += g * weight;
          s[2] += b * weight;
          s[3] += weight;
        }
        let total = 0,
          best = -1,
          bestW = 0;
        for (let i = 0; i < BINS; i++) {
          total += w[i];
          const score = w[i] + 0.5 * w[(i + BINS - 1) % BINS] + 0.5 * w[(i + 1) % BINS];
          if (score > bestW) {
            bestW = score;
            best = i;
          }
        }
        if (total > 6 && best >= 0 && bestW > 2) {
          let rr = 0,
            gg = 0,
            bb = 0,
            ww = 0;
          for (const k of [(best + BINS - 1) % BINS, best, (best + 1) % BINS]) {
            rr += sum[k][0];
            gg += sum[k][1];
            bb += sum[k][2];
            ww += sum[k][3];
          }
          if (ww > 0) {
            const hsl = rgbToHsl(rr / ww, gg / ww, bb / ww);
            acc = { h: hsl[0], s: hsl[1] };
          }
        }
      }
    } catch {
      acc = null;
    } // canvas недоступен (например, чужая обложка) - откат на нейтральный
    if (url) accentCache.set(url, acc);
  }
  setCoverAccent(acc);
}
