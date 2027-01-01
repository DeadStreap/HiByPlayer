import { describe, expect, it } from "vitest";
import {
  catalogAlbumByKey,
  catalogAlbumTracks,
  catalogArtistByKey,
  findCatalogAlbum,
  findCatalogArtist,
} from "../src/catalog-utils.js";

const catalog = {
  artists: [
    { key: "a1", name: "Кино" },
    { key: "a2", name: "The Beatles" },
    { key: "a3", name: "Алиса" },
  ],
  albums: [
    { key: "al1", name: "Группа крови", device: "Группа крови (flac)", artist_key: "a1" },
    { key: "al2", name: "Abbey Road", device: "Abbey Road", artist_key: "a2" },
    { key: "al3", name: "Одна", device: "Single", artist_key: "a3" },
  ],
  tracks: [
    { uuid: "t1", album_key: "al1", name: "Группа крови" },
    { uuid: "t2", album_key: "al1", name: "Закрой за мной дверь" },
    { uuid: "t3", album_key: "al2", name: "Come Together" },
  ],
};

describe("catalog lookups by key", () => {
  it("finds albums, artists and album tracks", () => {
    expect(catalogAlbumByKey(catalog, "al1")).toBe(catalog.albums[0]);
    expect(catalogArtistByKey(catalog, "a2")).toBe(catalog.artists[1]);
    expect(catalogAlbumTracks(catalog, "al1").map((t) => t.uuid)).toEqual(["t1", "t2"]);
    expect(catalogAlbumTracks(catalog, "missing")).toEqual([]);
  });

  it("returns null or empty without a catalog", () => {
    expect(catalogAlbumByKey(null, "al1")).toBeNull();
    expect(catalogArtistByKey(null, "a1")).toBeNull();
    expect(catalogAlbumTracks(null, "al1")).toEqual([]);
  });
});

describe("findCatalogArtist", () => {
  it("matches full names case-insensitively and ignores whitespace", () => {
    expect(findCatalogArtist(catalog, "  кино ")).toBe(catalog.artists[0]);
    expect(findCatalogArtist(catalog, "the beatles")).toBe(catalog.artists[1]);
  });

  it("matches by primary artist in collaborations", () => {
    expect(findCatalogArtist(catalog, "Кино, Виктор Цой")).toBe(catalog.artists[0]);
    expect(findCatalogArtist(catalog, "The Beatles feat. Ringo")).toBe(catalog.artists[1]);
  });

  it("falls back to partial matches for longer names", () => {
    expect(findCatalogArtist(catalog, "Beatles")).toBe(catalog.artists[1]);
  });

  it("does not partial-match one-character names and handles missing input", () => {
    expect(findCatalogArtist(catalog, "К")).toBeNull();
    expect(findCatalogArtist(catalog, "")).toBeNull();
    expect(findCatalogArtist(null, "Кино")).toBeNull();
    expect(findCatalogArtist(catalog, "Нет такого")).toBeFalsy();
  });
});

describe("findCatalogAlbum", () => {
  it("matches album names and device names case-insensitively", () => {
    expect(findCatalogAlbum(catalog, "  группа крови ")).toBe(catalog.albums[0]);
    expect(findCatalogAlbum(catalog, "abbey road")).toBe(catalog.albums[1]);
  });

  it("matches by device title", () => {
    expect(findCatalogAlbum(catalog, "Группа крови (flac)")).toBe(catalog.albums[0]);
    expect(findCatalogAlbum(catalog, "single")).toBe(catalog.albums[2]);
  });

  it("falls back to partial matches only for names longer than two characters", () => {
    expect(findCatalogAlbum(catalog, "Abbey")).toBe(catalog.albums[1]);
    expect(findCatalogAlbum(catalog, "Од")).toBeNull();
    expect(findCatalogAlbum(catalog, "Одна")).toBe(catalog.albums[2]);
  });

  it("handles missing input", () => {
    expect(findCatalogAlbum(null, "Abbey Road")).toBeNull();
    expect(findCatalogAlbum(catalog, "")).toBeNull();
    expect(findCatalogAlbum(catalog, "missing")).toBeFalsy();
  });
});
