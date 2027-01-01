import { describe, expect, it } from "vitest";
import {
  SEARCH_SUGGEST_KINDS,
  searchKindUri,
  searchListSongsUri,
  searchSuggestionSub,
} from "../src/search-utils.js";

describe("SEARCH_SUGGEST_KINDS", () => {
  it("covers songs, albums, artists and genres", () => {
    expect(SEARCH_SUGGEST_KINDS.map((k) => k.kind)).toEqual(["songs", "albums", "artists", "genres"]);
    for (const k of SEARCH_SUGGEST_KINDS) {
      expect(k.label).toBeTruthy();
      expect(k.uriHead.startsWith("3#")).toBe(true);
      expect(k.count).toBeGreaterThan(0);
    }
  });
});

describe("searchKindUri", () => {
  it("builds search URIs for each kind", () => {
    expect(searchKindUri("songs", "кино")).toBe("3#1@[07]кино@[01]");
    expect(searchKindUri("albums", "кино")).toBe("3#0@[07]кино@[05]");
    expect(searchKindUri("artists", "кино")).toBe("3#0@[07]кино@[03]");
    expect(searchKindUri("genres", "рок")).toBe("3#0@[07]рок@[04]");
  });
});

describe("searchListSongsUri", () => {
  it("maps suggestion types to list URIs", () => {
    expect(searchListSongsUri("album", "Группа крови")).toBe("2#1@[05]Группа крови");
    expect(searchListSongsUri("artist", "Кино")).toBe("2#1@[03]Кино");
    expect(searchListSongsUri("genre", "Рок")).toBe("2#1@[04]Рок");
    expect(searchListSongsUri("song", "Песня")).toBe("");
    expect(searchListSongsUri("unknown", "x")).toBe("");
  });
});

describe("searchSuggestionSub", () => {
  it("describes song suggestions", () => {
    expect(searchSuggestionSub({ type: "song", artist: "Кино", sampleBits: 24 })).toBe("Кино · 24 бит");
    expect(searchSuggestionSub({ type: "song", artist: "Кино" })).toBe("Кино");
    expect(searchSuggestionSub({ type: "song" })).toBe("Трек");
  });

  it("describes grouped suggestions with Russian plurals", () => {
    expect(searchSuggestionSub({ type: "album", count: 1 })).toBe("Альбом · 1 трек");
    expect(searchSuggestionSub({ type: "artist", count: 3 })).toBe("Артист · 3 трека");
    expect(searchSuggestionSub({ type: "genre", count: 5 })).toBe("Жанр · 5 треков");
    expect(searchSuggestionSub({ type: "album" })).toBe("Альбом");
  });
});
