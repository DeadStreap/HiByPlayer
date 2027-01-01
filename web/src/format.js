/* Чистые функции форматирования и мелкие строковые утилиты. */

export function fmtTime(ms) {
  if (!(ms >= 0)) return "0:00";
  const s = Math.floor(ms / 1000),
    h = Math.floor(s / 3600),
    m = Math.floor(s / 60) % 60,
    ss = String(s % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${m}:${ss}`;
}
export function fmtRate(hz) {
  if (!hz) return "";
  const k = hz / 1000;
  return `${Number.isInteger(k) ? k : k.toFixed(1)} кГц`;
}
export function volText(value, max) {
  if (value == null) return "-";
  return `${Math.round(((+value || 0) / (max || 100)) * 100)}%`;
}

export function ext(path) {
  const m = /\.([a-z0-9]+)$/i.exec(path || "");
  return m ? m[1].toUpperCase() : "";
}
export function hueOf(name) {
  let h = 7;
  for (let i = 0; i < name.length; i++) h = (h * 31 + name.charCodeAt(i)) >>> 0;
  return h % 360;
}
export function artStyle(name) {
  const h = hueOf(name || "♪"),
    h2 = (h + 42) % 360;
  return `background:linear-gradient(135deg,hsl(${h},62%,66%),hsl(${h2},58%,44%))`;
}

export function clampNum(v, lo, hi) {
  return Math.min(hi, Math.max(lo, v));
}

export function formatBadge(m) {
  const parts = [];
  const f = ext(m.path);
  if (f) parts.push(f);
  if (m.sample_bits) parts.push(`${m.sample_bits} бит`);
  if (m.sample_rate) parts.push(fmtRate(m.sample_rate));
  return parts.join(" · ");
}

export function normText(v) {
  return String(v || "")
    .trim()
    .toLocaleLowerCase("ru");
}
export function primaryArtistName(name) {
  return String(name || "")
    .split(/\s*(?:,|\bfeat\.?\b|\bft\.?\b)\s*/i)[0]
    .trim();
}

export function plural(n, one, few, many) {
  const m10 = n % 10,
    m100 = n % 100;
  if (m10 === 1 && m100 !== 11) return one;
  if (m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14)) return few;
  return many;
}
