import { ROOT_FILES } from "./constants.js";

/* Разбор и сборка URI медиатеки плеера. */

export const catOf = (uri) => uri.slice(5, 7);
export const isFiles = (uri) => catOf(uri) === "06";
export const isAudioFile = (it) => it.data === 80 || it.data === 81;

/* папка/диск в «Файлах»: полный URI собирается из <path> элемента, а не из uuid */
export function fileChildUri(baseUri, it) {
  if (baseUri === ROOT_FILES) return ROOT_FILES + it.name;
  const m = /<path>(.*?)<cue_id>/.exec(String(it.uuid || ""));
  let path = (m ? m[1] : String(it.uuid || "")).replace(/\*$/, "");
  path = path
    .replace(/\//g, "\\")
    .replace(/^([A-Za-z]):[\\/]*/, "$1\\")
    .replace(/^\\+/, "");
  if (path && !path.endsWith("\\")) path += "\\";
  return ROOT_FILES + path;
}

export function childUri(uri, it) {
  if (isFiles(uri)) return fileChildUri(uri, it);
  const m = /^3#0@\[07\](.*)@\[(\d\d)\]$/.exec(uri);
  if (m) {
    const p = { "05": "2#1@[05]", "03": "3#0@[03]", "04": "3#0@[04]" }[m[2]];
    return p + it.name + (m[2] === "05" ? "" : "@[05]");
  }
  if (uri === "1#0@[03]" || uri === "1#0@[04]") return `3#0@[${catOf(uri)}]${it.name}@[05]`;
  return `${+uri[0] + 1}#1${uri.slice(3)}${it.name}`;
}

export function songsUriForCard(v, it) {
  if (isFiles(v.uri)) return null;
  const uri = childUri(v.uri, it);
  /* список списков (артист → альбомы, жанр → альбомы) в очередь не годится */
  return uri.length > 2 && uri[2] === "0" ? null : uri;
}

export function trackFormat(uuid) {
  const m = /\.([a-z0-9]{2,5})<cue_id>/i.exec(String(uuid || ""));
  return m ? m[1].toUpperCase() : "";
}
