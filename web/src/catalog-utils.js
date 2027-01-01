import { normText, primaryArtistName } from "./format.js";

/* Чистый поиск по собранному каталогу артистов и альбомов. */

export function catalogAlbumByKey(catalog, key) {
  return catalog ? catalog.albums.find((a) => a.key === key) : null;
}

export function catalogArtistByKey(catalog, key) {
  return catalog ? catalog.artists.find((a) => a.key === key) : null;
}

export function catalogAlbumTracks(catalog, key) {
  return catalog ? catalog.tracks.filter((t) => t.album_key === key) : [];
}

export function findCatalogArtist(catalog, name) {
  if (!catalog || !name) return null;
  const want = normText(name),
    primary = normText(primaryArtistName(name));
  return (
    catalog.artists.find((a) => normText(a.name) === want) ||
    catalog.artists.find((a) => normText(a.name) === primary) ||
    (primary.length > 1
      ? catalog.artists.find((a) => {
          const n = normText(a.name);
          return n.includes(primary) || primary.includes(n);
        })
      : null)
  );
}

export function findCatalogAlbum(catalog, name) {
  if (!catalog || !name) return null;
  const want = normText(name);
  return (
    catalog.albums.find((a) => normText(a.name) === want) ||
    catalog.albums.find((a) => normText(a.device) === want) ||
    (want.length > 2
      ? catalog.albums.find((a) => {
          const n = normText(a.name);
          return n.includes(want) || want.includes(n);
        })
      : null)
  );
}
