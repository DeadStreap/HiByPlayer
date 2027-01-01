import { describe, expect, it } from "vitest";
import { queueMode, queueSignature, queueSnapshotForUndo } from "../src/queue-model.js";

describe("queueMode", () => {
  it("prefers explicit mode and falls back to shuffle flag", () => {
    expect(queueMode(null)).toBe(1);
    expect(queueMode({ mode: 3, shuffle: true })).toBe(3);
    expect(queueMode({ shuffle: true })).toBe(4);
    expect(queueMode({ shuffle: false })).toBe(1);
    expect(queueMode({})).toBe(1);
  });
});

describe("queueSignature", () => {
  it("uses version when present", () => {
    expect(queueSignature({ version: 7, items: [{ id: 1 }] })).toBe("v7");
    expect(queueSignature({ version: 0 })).toBe("v0");
  });

  it("builds a signature from items, position and owner", () => {
    expect(queueSignature({ items: [{ id: 1 }, { id: 2 }], pos: 0, owner: true })).toBe("1,2|0|1");
    expect(queueSignature({ items: [], pos: null, owner: false })).toBe("|-1|0");
    expect(queueSignature({ items: [{ id: "a" }] })).toBe("a|-1|0");
    expect(queueSignature(null)).toBe("|-1|0");
  });

  it("changes when items, pos or owner change", () => {
    const a = { items: [{ id: 1 }, { id: 2 }], pos: 0, owner: false };
    expect(queueSignature(a)).not.toBe(queueSignature({ ...a, pos: 1 }));
    expect(queueSignature(a)).not.toBe(queueSignature({ ...a, owner: true }));
    expect(queueSignature(a)).not.toBe(queueSignature({ ...a, items: [{ id: 2 }, { id: 1 }] }));
  });
});

describe("queueSnapshotForUndo", () => {
  it("returns null without a track list", () => {
    expect(queueSnapshotForUndo(null)).toBeNull();
    expect(queueSnapshotForUndo({})).toBeNull();
    expect(queueSnapshotForUndo({ items: "nope" })).toBeNull();
  });

  it("copies items and defaults optional fields", () => {
    const q = { items: [{ id: 1, name: "A" }, { id: 2 }], pos: 1, owner: true, mode: 2, source: "home" };
    const snap = queueSnapshotForUndo(q);
    expect(snap).toEqual({
      pos: 1,
      owner: true,
      mode: 2,
      source: "home",
      items: [{ id: 1, name: "A" }, { id: 2 }],
    });
    expect(snap.items).not.toBe(q.items);
    expect(snap.items[0]).not.toBe(q.items[0]);
    snap.items[0].name = "changed";
    expect(q.items[0].name).toBe("A");
  });

  it("derives mode from shuffle and defaults missing fields", () => {
    const snap = queueSnapshotForUndo({ items: [{ id: 1 }], shuffle: true });
    expect(snap).toEqual({ pos: undefined, owner: false, mode: 4, source: "", items: [{ id: 1 }] });
  });
});
