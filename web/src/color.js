import { clampNum } from "./format.js";

/* --- цветовые утилиты: HSL, контраст и производные акцента --- */
export function hexToRgb(hex) {
  const m = /^#?([0-9a-f]{6})$/i.exec(String(hex || "").trim());
  if (!m) return [0, 0, 0];
  const n = parseInt(m[1], 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}
export function rgbToHsl(r, g, b) {
  r /= 255;
  g /= 255;
  b /= 255;
  const mx = Math.max(r, g, b),
    mn = Math.min(r, g, b),
    d = mx - mn;
  let h = 0;
  if (d) {
    if (mx === r) h = ((g - b) / d + 6) % 6;
    else if (mx === g) h = (b - r) / d + 2;
    else h = (r - g) / d + 4;
    h *= 60;
  }
  const l = (mx + mn) / 2;
  const s = d ? d / (1 - Math.abs(2 * l - 1)) : 0;
  return [h, s, l];
}
export function hslToRgb(h, s, l) {
  h = ((h % 360) + 360) % 360;
  const c = (1 - Math.abs(2 * l - 1)) * s;
  const x = c * (1 - Math.abs(((h / 60) % 2) - 1));
  const m = l - c / 2;
  let r = 0,
    g = 0,
    b = 0;
  if (h < 60) {
    r = c;
    g = x;
  } else if (h < 120) {
    r = x;
    g = c;
  } else if (h < 180) {
    g = c;
    b = x;
  } else if (h < 240) {
    g = x;
    b = c;
  } else if (h < 300) {
    r = x;
    b = c;
  } else {
    r = c;
    b = x;
  }
  return [Math.round((r + m) * 255), Math.round((g + m) * 255), Math.round((b + m) * 255)];
}
export function relLuminance(rgb) {
  const f = (c) => {
    c /= 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * f(rgb[0]) + 0.7152 * f(rgb[1]) + 0.0722 * f(rgb[2]);
}
export function contrastRatio(a, b) {
  const la = relLuminance(a),
    lb = relLuminance(b);
  const hi = Math.max(la, lb),
    lo = Math.min(la, lb);
  return (hi + 0.05) / (lo + 0.05);
}
const ACCENT_VARS = ["--accent", "--accent-hover", "--accent-soft", "--accent-glow", "--on-accent"];
export function accentVarsFor(base, theme) {
  const useDark = theme === "dark";
  const h = useDark ? base.hDark : base.hLight;
  const s = clampNum(useDark ? base.sDark : base.sLight, 0.5, 0.86);
  let l = clampNum(useDark ? base.lDark : base.lLight, 0.2, 0.86);
  const surface = useDark ? [28, 28, 30] : [255, 255, 255];
  let rgb = hslToRgb(h, s, l),
    guard = 0;
  /* гарантия читаемости акцента как текста на поверхности темы (WCAG AA) */
  while (contrastRatio(rgb, surface) < 4.5 && guard++ < 18) {
    const next = clampNum(l + (useDark ? 0.02 : -0.02), 0.16, 0.9);
    if (next === l) break;
    l = next;
    rgb = hslToRgb(h, s, l);
  }
  const hover = hslToRgb(h, s, clampNum(l + 0.05, 0.16, 0.92));
  const onAccent = contrastRatio(rgb, [255, 255, 255]) >= contrastRatio(rgb, [16, 16, 18]) ? "#ffffff" : "#101012";
  return {
    "--accent": `rgb(${rgb[0]},${rgb[1]},${rgb[2]})`,
    "--accent-hover": `rgb(${hover[0]},${hover[1]},${hover[2]})`,
    "--accent-soft": `rgba(${rgb[0]},${rgb[1]},${rgb[2]},${useDark ? 0.2 : 0.12})`,
    "--accent-glow": `rgba(${rgb[0]},${rgb[1]},${rgb[2]},${useDark ? 0.38 : 0.32})`,
    "--on-accent": onAccent,
  };
}
export function paintAccentVars(el, vars) {
  for (const k of ACCENT_VARS) {
    if (vars) el.style.setProperty(k, vars[k]);
    else el.style.removeProperty(k);
  }
}
