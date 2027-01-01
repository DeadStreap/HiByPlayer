import { plural } from "./format.js";

/* Чистые помощники поиска: виды подсказок, URI и подписи. */

export const SEARCH_SUGGEST_KINDS = [
  { kind: "songs", label: "Песни", uriHead: "3#1@[07]", tail: "@[01]", count: 5 },
  { kind: "albums", label: "Альбомы", uriHead: "3#0@[07]", tail: "@[05]", count: 4 },
  { kind: "artists", label: "Артисты", uriHead: "3#0@[07]", tail: "@[03]", count: 4 },
  { kind: "genres", label: "Жанры", uriHead: "3#0@[07]", tail: "@[04]", count: 4 },
];

export function searchKindUri(kind, q) {
  const k = SEARCH_SUGGEST_KINDS.find((x) => x.kind === kind);
  return k.uriHead + q + k.tail;
}

export function searchListSongsUri(type, name) {
  if (type === "album") return `2#1@[05]${name}`;
  if (type === "artist") return `2#1@[03]${name}`;
  if (type === "genre") return `2#1@[04]${name}`;
  return "";
}

export function searchSuggestionSub(item) {
  if (item.type === "song") {
    return [item.artist, item.sampleBits ? `${item.sampleBits} бит` : ""].filter(Boolean).join(" · ") || "Трек";
  }
  const kindName = item.type === "album" ? "Альбом" : item.type === "artist" ? "Артист" : "Жанр";
  return item.count ? `${kindName} · ${item.count} ${plural(item.count, "трек", "трека", "треков")}` : kindName;
}
