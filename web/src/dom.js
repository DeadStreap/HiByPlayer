/* Базовая DOM-утилита: короткий доступ к элементам по id. */
/**
 * @param {string} id
 * @returns {any}
 */
export const $ = (id) => document.getElementById(id);

export function actBtn(label, fn, ghost) {
  const b = document.createElement("button");
  b.className = `btn${ghost ? " ghost" : ""}`;
  b.textContent = label;
  b.onclick = fn;
  return b;
}
