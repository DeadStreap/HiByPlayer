import { toast } from "./toast.js";

export const API_TIMEOUT = 30000;
export function readApiToken() {
  let token = "";
  try {
    token = new URLSearchParams(location.search).get("token") || "";
    if (token) sessionStorage.setItem("hiby_token", token);
    else token = sessionStorage.getItem("hiby_token") || "";
  } catch {
    /* storage может быть недоступен */
  }
  return token;
}
export const API_TOKEN = readApiToken();
export function withToken(url) {
  if (!API_TOKEN) return url;
  return `${url}${url.includes("?") ? "&" : "?"}token=${encodeURIComponent(API_TOKEN)}`;
}
export function tokenHeaders(extra) {
  const headers = Object.assign({}, extra || {});
  if (API_TOKEN) headers["X-HiBy-Token"] = API_TOKEN;
  return headers;
}
/* ======================================================= API */
export function abortError() {
  /** @type {Error & { silent?: boolean }} */
  const e = new Error("Запрос отменён");
  e.name = "AbortError";
  e.silent = true;
  return e;
}
export function isAbortError(e) {
  return !!e && (e.name === "AbortError" || e.silent === true);
}
/* signal - необязательный внешний AbortController.signal: им отменяются
   устаревшие запросы при переходе по медиатеке и быстром вводе поиска. */
export async function api(path, body, timeoutMs, signal) {
  if (signal?.aborted) throw abortError();
  const ctrl = new AbortController();
  let timedOut = false;
  const onAbort = () => ctrl.abort();
  if (signal) signal.addEventListener("abort", onAbort, { once: true });
  const timer = setTimeout(() => {
    timedOut = true;
    ctrl.abort();
  }, timeoutMs || API_TIMEOUT);
  const opt = { signal: ctrl.signal };
  if (body !== undefined) {
    opt.method = "POST";
    opt.headers = tokenHeaders({ "Content-Type": "application/json" });
    opt.body = JSON.stringify(body);
  } else if (API_TOKEN) {
    opt.headers = tokenHeaders();
  }
  try {
    const r = await fetch(path, opt);
    let j = {};
    try {
      j = await r.json();
    } catch (e) {
      if (e && e.name === "AbortError") throw e;
      j = {};
    }
    if (!r.ok) throw new Error(j.error || `HTTP ${r.status}`);
    return j;
  } catch (e) {
    if (e && e.name === "AbortError") {
      if (signal?.aborted && !timedOut) throw abortError();
      throw new Error("Мост не ответил вовремя");
    }
    throw e;
  } finally {
    clearTimeout(timer);
    if (signal) signal.removeEventListener("abort", onAbort);
  }
}
export function control(cmd, value) {
  return api("/api/control", { cmd, value }).catch((e) => toast(e.message));
}
