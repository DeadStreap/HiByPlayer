import { api, control, withToken } from "./api.js";
import { MODES } from "./constants.js";
import { coverApi, coverUrl } from "./covers.js";
import { $ } from "./dom.js";
import { artStyle, fmtTime } from "./format.js";
import { extractCoverAccent, setCoverAccent } from "./prefs.js";
import { queueMode } from "./queue.js";
import { store } from "./state.js";
import { toast } from "./toast.js";
import { setFill } from "./volume.js";

/* ---- воспроизведение, прогресс и обложка текущего трека ---- */
let posBase = 0,
  posAt = 0; // интерполяция прогресса
let dragging = null; // "seek" | "ov-seek" | "np-timeline"
let coverGeneration = 0;
export function updateCover() {
  /* цепочка источников: обложка с плеера → альбом из сети → трек из сети → плитка.
     coverGeneration отсекает ответы прошлого трека: медленная картинка «A»
     не должна перерисовать уже показанную обложку «B». */
  const token = ++coverGeneration;
  const m = store.state.meta || {};
  const chain = [];
  if (store.state.connected && store.state.cover_version)
    chain.push(withToken(`/api/cover?v=${store.state.cover_version}`));
  if (m.album) chain.push(coverApi({ album: m.album, artist: m.artist }));
  if (m.title) chain.push(coverApi({ song: m.title, artist: m.artist }));
  tryCoverChain(chain, 0, token);
}
function tryCoverChain(chain, i, token) {
  if (token !== coverGeneration) return;
  if (i >= chain.length) {
    const name = store.state.meta?.title || "♪";
    for (const id of ["np-cover", "ov-cover"]) {
      const el = $(id);
      el.style.backgroundImage = artStyle(name);
      el.textContent = "♪";
    }
    $("ov-bg").style.backgroundImage = "";
    setCoverAccent(null);
    return;
  }
  const url = coverUrl(chain[i]),
    probe = new Image();
  probe.onload = () => {
    if (token !== coverGeneration) return;
    for (const id of ["np-cover", "ov-cover"]) {
      const el = $(id);
      el.style.backgroundImage = `url(${url})`;
      el.textContent = "";
    }
    $("ov-bg").style.backgroundImage = `url(${url})`;
    extractCoverAccent(url, probe);
  };
  probe.onerror = () => {
    if (token === coverGeneration) tryCoverChain(chain, i + 1, token);
  };
  probe.src = url;
}

export function tick() {
  const dur = store.state.meta?.duration || 0;
  let pos = posBase + (store.state.play_state === 1 && posAt ? performance.now() - posAt : 0);
  if (dur) pos = Math.min(pos, dur);
  if (!dragging) {
    for (const id of ["seek", "ov-seek", "np-timeline"]) {
      const r = $(id);
      r.max = dur || 1000;
      r.value = dur ? pos : 0;
      setFill(r);
    }
    $("t-pos").textContent = fmtTime(pos);
    $("ov-pos").textContent = fmtTime(pos);
  }
  $("t-dur").textContent = fmtTime(dur);
  $("ov-dur").textContent = fmtTime(dur);
}
setInterval(tick, 250);
$("btn-play").onclick = $("ov-play").onclick = () => control("toggle");
$("btn-prev").onclick = $("ov-prev").onclick = () => control("prev");
$("btn-next").onclick = $("ov-next").onclick = () => control("next");
$("btn-mode").onclick = $("ov-mode").onclick = () => {
  const q = store.state.queue;
  const cur = q?.owner ? queueMode(q) : store.state.play_mode || 1;
  control("mode", (cur % 4) + 1);
};

function bindSeek(id) {
  const r = $(id);
  r.addEventListener("input", () => {
    dragging = id;
    setFill(r);
    const t = id === "ov-seek" ? "ov-pos" : "t-pos";
    $(t).textContent = fmtTime(+r.value);
  });
  r.addEventListener("change", () => {
    dragging = null;
    if (!store.state.meta?.duration) return;
    posBase = +r.value;
    posAt = performance.now();
    control("seek", Math.round(+r.value));
  });
}
bindSeek("seek");
bindSeek("ov-seek");
bindSeek("np-timeline");
export function currentPlayMode() {
  const q = store.state.queue;
  return q?.owner ? queueMode(q) : store.state.play_mode || 1;
}
export function setPlayMode(next) {
  if (!store.state.connected) return;
  control("mode", next);
  const m = MODES[next];
  if (m) toast(`Режим: ${m[0]}`);
}

export function syncProgress(s, prev) {
  if (s.progress != null && (s.progress !== prev.progress || s.progress_at !== prev.progress_at)) {
    posBase = s.progress;
    posAt = performance.now();
  }
}
export async function play(body) {
  try {
    const r = await api("/api/play", body, 45000);
    if (!r.ok) toast(`Плеер не начал воспроизведение (код ${r.code})`);
  } catch (e) {
    toast(e.message);
  }
}
