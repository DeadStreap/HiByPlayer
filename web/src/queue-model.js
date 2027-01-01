/* Чистая логика модели очереди: режим, подпись состояния и снимок для Undo. */

export function queueMode(q) {
  if (!q) return 1;
  if (q.mode != null) return q.mode;
  return q.shuffle ? 4 : 1;
}

export function queueSignature(q) {
  q = q || {};
  if (q.version != null) return `v${q.version}`; // версия есть и в компактном состоянии
  return `${(q.items || []).map((it) => it.id).join(",")}|${q.pos == null ? -1 : q.pos}|${q.owner ? 1 : 0}`;
}

export function queueSnapshotForUndo(q) {
  if (!q || !Array.isArray(q.items)) return null;
  return {
    pos: q.pos,
    owner: !!q.owner,
    mode: queueMode(q),
    source: q.source || "",
    items: q.items.map((it) => Object.assign({}, it)),
  };
}
