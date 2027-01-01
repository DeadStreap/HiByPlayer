/* Общие константы навигации и списков. */

export const PAGE = 60;
export const ROOT_FILES = "2#0@[06]\\";
export const MODES = {
  1: ["Подряд", "i-order"],
  2: ["Повтор всех", "i-repeat"],
  3: ["Повтор трека", "i-repeat1"],
  4: ["Вперемешку", "i-shuffle"],
};
export const HOME_VIEW = "home";
export const QUEUE_VIEW = "queue";
export const SETTINGS_VIEW = "settings";
export const NAV = [
  ["Главная", HOME_VIEW, "i-home"],
  ["Медиатека", null, null],
  ["Альбомы", "1#0@[05]", "i-album"],
  ["Артисты", "1#0@[03]", "i-artist"],
  ["Жанры", "1#0@[04]", "i-genre"],
  ["Плейлисты", "1#0@[02]", "i-list"],
  ["Песни", "1#1@[01]", "i-note"],
  ["Избранное", "1#1@[08]", "i-heart"],
  ["Недавние", "1#1@[09]", "i-clock"],
  ["Очередь", QUEUE_VIEW, "i-list"],
  ["Папки", ROOT_FILES, "i-folder"],
  ["Настройки", SETTINGS_VIEW, "i-settings"],
];
export function navIndexOf(uri) {
  return NAV.findIndex((n) => n[1] === uri);
}
