import { afterEach, describe, expect, it, vi } from "vitest";
import {
  ACCENT_PRESETS,
  darkQuery,
  loadPrefs,
  OVERLAY_BGS,
  OVERLAY_LAYOUTS,
  PREF_DEFAULTS,
  PREFS_KEY,
  prefs,
  resolvedTheme,
  savePrefs,
  THEMES,
} from "../src/prefs.js";

function installStorage(store = new Map()) {
  const ls = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
    clear: () => store.clear(),
  };
  vi.stubGlobal("localStorage", ls);
  return store;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("prefs presets", () => {
  it("expose unique ids and valid defaults", () => {
    expect(new Set(ACCENT_PRESETS.map((x) => x.id)).size).toBe(ACCENT_PRESETS.length);
    expect(new Set(OVERLAY_LAYOUTS.map((x) => x.id)).size).toBe(OVERLAY_LAYOUTS.length);
    expect(new Set(OVERLAY_BGS.map((x) => x.id)).size).toBe(OVERLAY_BGS.length);
    expect(new Set(THEMES.map((x) => x.id)).size).toBe(THEMES.length);
    expect(PREF_DEFAULTS.theme).toBe("system");
    expect(PREF_DEFAULTS.accent).toBe("auto");
    expect(PREF_DEFAULTS.textScale).toBe(100);
    expect(PREF_DEFAULTS.layout).toBe("center");
    expect(PREF_DEFAULTS.bg).toBe("ambient");
  });
});

describe("loadPrefs", () => {
  it("returns defaults on missing or corrupt storage", () => {
    installStorage();
    expect(loadPrefs()).toEqual(PREF_DEFAULTS);

    installStorage(new Map([[PREFS_KEY, "{bad json"]]));
    expect(loadPrefs()).toEqual(PREF_DEFAULTS);
  });

  it("accepts valid values", () => {
    const raw = {
      theme: "dark",
      accent: "violet",
      textScale: 115,
      layout: "side",
      bg: "cover",
      compact: true,
      onboarded: true,
    };
    installStorage(new Map([[PREFS_KEY, JSON.stringify(raw)]]));
    expect(loadPrefs()).toEqual(raw);
  });

  it("rounds textScale to 5 and rejects out-of-range values", () => {
    installStorage(new Map([[PREFS_KEY, JSON.stringify({ textScale: 97 })]]));
    expect(loadPrefs().textScale).toBe(95);

    installStorage(new Map([[PREFS_KEY, JSON.stringify({ textScale: 89 })]]));
    expect(loadPrefs().textScale).toBe(100);

    installStorage(new Map([[PREFS_KEY, JSON.stringify({ textScale: 121 })]]));
    expect(loadPrefs().textScale).toBe(100);

    installStorage(new Map([[PREFS_KEY, JSON.stringify({ textScale: "abc" })]]));
    expect(loadPrefs().textScale).toBe(100);
  });

  it("drops unknown ids and wrong types", () => {
    const raw = {
      theme: "neon",
      accent: "brown",
      layout: "grid",
      bg: "video",
      compact: "yes",
      onboarded: 1,
    };
    installStorage(new Map([[PREFS_KEY, JSON.stringify(raw)]]));
    expect(loadPrefs()).toEqual(PREF_DEFAULTS);
  });

  it("ignores non-object JSON payloads", () => {
    installStorage(new Map([[PREFS_KEY, JSON.stringify(["dark"])]]));
    expect(loadPrefs()).toEqual(PREF_DEFAULTS);

    installStorage(new Map([[PREFS_KEY, "null"]]));
    expect(loadPrefs()).toEqual(PREF_DEFAULTS);
  });
});

describe("savePrefs", () => {
  it("writes current prefs as JSON", () => {
    const store = installStorage();
    savePrefs();
    expect(JSON.parse(store.get(PREFS_KEY))).toEqual(prefs);
  });

  it("does not throw when storage is unavailable", () => {
    vi.stubGlobal("localStorage", {
      getItem: () => {
        throw new Error("blocked");
      },
      setItem: () => {
        throw new Error("blocked");
      },
    });
    expect(() => savePrefs()).not.toThrow();
  });
});

describe("resolvedTheme", () => {
  it("returns explicit theme or follows system preference", () => {
    const prevTheme = prefs.theme;
    const prevMatches = darkQuery.matches;
    try {
      prefs.theme = "dark";
      expect(resolvedTheme()).toBe("dark");
      prefs.theme = "light";
      expect(resolvedTheme()).toBe("light");
      prefs.theme = "system";
      darkQuery.matches = false;
      expect(resolvedTheme()).toBe("light");
      darkQuery.matches = true;
      expect(resolvedTheme()).toBe("dark");
    } finally {
      prefs.theme = prevTheme;
      darkQuery.matches = prevMatches;
    }
  });
});
