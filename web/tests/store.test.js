import { beforeEach, describe, expect, it, vi } from "vitest";
import { createSseStore, mergeSnapshot, parseStateEvent } from "../src/store.js";

class FakeEventSource {
  constructor(url) {
    this.url = url;
    this.listeners = new Map();
    this.closed = false;
    FakeEventSource.instances.push(this);
  }
  addEventListener(type, fn) {
    const arr = this.listeners.get(type) || [];
    arr.push(fn);
    this.listeners.set(type, arr);
  }
  emit(type, data) {
    for (const fn of this.listeners.get(type) || []) fn({ data });
  }
  close() {
    this.closed = true;
  }
}
FakeEventSource.instances = [];

function makeStore(overrides = {}) {
  const scheduled = [];
  const fetchState = vi.fn(() => Promise.resolve({ connected: true }));
  const store = createSseStore({
    fetchState,
    eventUrl: () => "/api/events",
    EventSourceImpl: FakeEventSource,
    schedule: (fn) => scheduled.push(fn),
    ...overrides,
  });
  const flush = () => {
    while (scheduled.length) scheduled.shift()();
  };
  return { store, scheduled, fetchState, flush };
}

beforeEach(() => {
  FakeEventSource.instances = [];
});

describe("parseStateEvent", () => {
  it("parses JSON objects and rejects the rest", () => {
    expect(parseStateEvent('{"connected":true}')).toEqual({ connected: true });
    expect(parseStateEvent("not json")).toBeNull();
    expect(parseStateEvent("[1,2]")).toBeNull();
    expect(parseStateEvent("null")).toBeNull();
    expect(parseStateEvent("42")).toBeNull();
    expect(parseStateEvent('"text"')).toBeNull();
  });
});

describe("mergeSnapshot", () => {
  it("returns next when there is nothing to merge", () => {
    const next = { connected: true };
    expect(mergeSnapshot(null, next)).toBe(next);
    expect(mergeSnapshot({ queue: { version: 1, items: [{ id: 1 }] } }, next)).toBe(next);
    expect(mergeSnapshot(null, { queue: { version: 1 } })).toEqual({ queue: { version: 1 } });
  });

  it("keeps loaded queue items when the queue version is unchanged", () => {
    const prev = { connected: true, queue: { version: 3, items: [{ id: 1 }, { id: 2 }], pos: 0 } };
    const next = { connected: false, queue: { version: 3, pos: 1 } };
    const merged = mergeSnapshot(prev, next);
    expect(merged.connected).toBe(false);
    expect(merged.queue).toEqual({ version: 3, pos: 1, items: [{ id: 1 }, { id: 2 }] });
    expect(prev.queue.items).toEqual([{ id: 1 }, { id: 2 }]);
  });

  it("takes next items when the queue version changed or prev had no list", () => {
    const prev = { queue: { version: 2, items: [{ id: 1 }] } };
    const next = { queue: { version: 3, items: [{ id: 9 }] } };
    expect(mergeSnapshot(prev, next)).toBe(next);
    const prevNoItems = { queue: { version: 2 } };
    const nextSame = { queue: { version: 2, items: [{ id: 9 }] } };
    expect(mergeSnapshot(prevNoItems, nextSame)).toBe(nextSame);
  });
});

describe("createSseStore state handling", () => {
  it("starts empty and connected to the bridge", () => {
    const { store } = makeStore();
    expect(store.state).toEqual({});
    expect(store.bridgeUp).toBe(true);
  });

  it("coalesces updates within one tick and passes previous state", () => {
    const { store, scheduled, flush } = makeStore();
    const events = [];
    store.subscribe((next, prev) => events.push([next, prev]));
    store.setState({ a: 1 });
    store.setState({ a: 2 });
    expect(scheduled.length).toBe(1);
    expect(events.length).toBe(0);
    flush();
    expect(events).toEqual([[{ a: 2 }, {}]]);

    store.setState({ a: 3 });
    flush();
    expect(events.length).toBe(2);
    expect(events[1]).toEqual([{ a: 3 }, { a: 2 }]);
  });

  it("stops notifying after unsubscribe", () => {
    const { store, flush } = makeStore();
    const fn = vi.fn();
    const off = store.subscribe(fn);
    off();
    store.setState({ a: 1 });
    flush();
    expect(fn).not.toHaveBeenCalled();
  });

  it("ignores invalid snapshots", () => {
    const { store, scheduled, flush } = makeStore();
    const fn = vi.fn();
    store.subscribe(fn);
    for (const bad of [null, undefined, [], "x", 42]) {
      expect(store.setState(bad)).toEqual({});
    }
    expect(scheduled.length).toBe(0);
    flush();
    expect(fn).not.toHaveBeenCalled();
  });

  it("merges queue items through setState", () => {
    const { store, flush } = makeStore();
    const events = [];
    store.subscribe((next) => events.push(next));
    store.setState({ queue: { version: 1, items: [{ id: "a" }] } });
    flush();
    store.setState({ queue: { version: 1 } });
    flush();
    expect(events.at(-1).queue).toEqual({ version: 1, items: [{ id: "a" }] });
  });

  it("refresh fetches state and swallows errors", async () => {
    const { store, fetchState, flush } = makeStore();
    await store.refresh();
    flush();
    expect(fetchState).toHaveBeenCalledTimes(1);
    expect(store.state).toEqual({ connected: true });

    const rejecting = makeStore({ fetchState: vi.fn(() => Promise.reject(new Error("offline"))) });
    await expect(rejecting.store.refresh()).resolves.toBeUndefined();
    expect(rejecting.store.state).toEqual({});
  });

  it("setQueue replaces queue without notifying listeners", () => {
    const { store, flush } = makeStore();
    const fn = vi.fn();
    store.subscribe(fn);
    store.setQueue({ version: 4, items: [] });
    flush();
    expect(store.state.queue).toEqual({ version: 4, items: [] });
    expect(fn).not.toHaveBeenCalled();
  });
});

describe("createSseStore EventSource bridge", () => {
  it("connects once and applies state events", () => {
    const { store, flush } = makeStore();
    const listeners = [];
    store.subscribe((next) => listeners.push(next));
    const es = store.connect();
    expect(es).toBeInstanceOf(FakeEventSource);
    expect(es.url).toBe("/api/events");
    expect(store.connect()).toBe(es);
    expect(FakeEventSource.instances.length).toBe(1);

    es.emit("state", '{"connected":true,"uuid":"u1"}');
    es.emit("state", "broken");
    flush();
    expect(listeners.length).toBe(1);
    expect(listeners[0]).toEqual({ connected: true, uuid: "u1" });
  });

  it("tracks bridge availability transitions", () => {
    const { store } = makeStore();
    const events = [];
    store.onBridgeChange((up, wasDown) => events.push([up, wasDown]));
    const es = store.connect();

    es.onopen();
    expect(store.bridgeUp).toBe(true);
    expect(events).toEqual([[true, false]]);

    es.onerror();
    expect(store.bridgeUp).toBe(false);
    expect(events).toEqual([
      [true, false],
      [false, false],
    ]);

    es.onerror();
    expect(events.length).toBe(2);

    es.onopen();
    expect(store.bridgeUp).toBe(true);
    expect(events.at(-1)).toEqual([true, true]);
  });

  it("supports closing and reconnecting", () => {
    const { store } = makeStore();
    const first = store.connect();
    store.close();
    expect(first.closed).toBe(true);
    const second = store.connect();
    expect(second).not.toBe(first);
    expect(FakeEventSource.instances.length).toBe(2);
  });

  it("accepts custom event urls", () => {
    const { store } = makeStore({ eventUrl: () => "/custom/events?token=x" });
    const es = store.connect();
    expect(es.url).toBe("/custom/events?token=x");
  });
});
