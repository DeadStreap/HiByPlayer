import { describe, expect, it } from "vitest";
import {
  cloneHomeFilter,
  homeFilterActive,
  homeListDesc,
  homePlayErrorForFilter,
  homePlayOkForFilter,
  HOME_FILTER_KEY,
  normHomeFilter,
  reconcileHomeFilter,
} from "../src/home-model.js";

describe("normHomeFilter", () => {
  it("returns an empty filter for invalid input", () => {
    expect(normHomeFilter(null)).toEqual({ genre: "", artists: [] });
    expect(normHomeFilter("x")).toEqual({ genre: "", artists: [] });
    expect(normHomeFilter({})).toEqual({ genre: "", artists: [] });
  });

  it("prefers genre over artists and trims it", () => {
    const f = normHomeFilter({ genre: "  Рок  ", artists: [{ key: "a", name: "A" }] });
    expect(f).toEqual({ genre: "Рок", artists: [] });
  });

  it("deduplicates valid artists", () => {
    const f = normHomeFilter({
      artists: [
        { key: "a", name: "A" },
        { key: "a", name: "A again" },
        { key: "", name: "No key" },
        { key: "b", name: "  " },
        null,
        "bad",
        { key: "b", name: " B " },
      ],
    });
    expect(f).toEqual({
      genre: "",
      artists: [
        { key: "a", name: "A" },
        { key: "b", name: "B" },
      ],
    });
  });
});

describe("cloneHomeFilter", () => {
  it("deep copies artists and handles empty input", () => {
    const src = { genre: "Рок", artists: [{ key: "a", name: "A" }] };
    const copy = cloneHomeFilter(src);
    expect(copy).toEqual(src);
    expect(copy.artists).not.toBe(src.artists);
    expect(copy.artists[0]).not.toBe(src.artists[0]);
    expect(cloneHomeFilter(null)).toEqual({ genre: "", artists: [] });
  });
});

describe("homeFilterActive", () => {
  it("is true when genre or artists are set", () => {
    expect(homeFilterActive(null)).toBe(false);
    expect(homeFilterActive({ genre: "", artists: [] })).toBe(false);
    expect(homeFilterActive({ genre: "Рок", artists: [] })).toBe(true);
    expect(homeFilterActive({ genre: "", artists: [{ key: "a", name: "A" }] })).toBe(true);
  });
});

describe("reconcileHomeFilter", () => {
  it("returns the same filter when catalog data is missing", () => {
    const f = { genre: "Рок", artists: [] };
    const res = reconcileHomeFilter(f, null);
    expect(res.filter).toBe(f);
    expect(res.changed).toBe(false);
  });

  it("updates genre spelling and clears missing genres", () => {
    const f = { genre: "рок", artists: [] };
    const res = reconcileHomeFilter(f, { genres: [{ name: "Рок", tracks: 3 }] });
    expect(res.changed).toBe(true);
    expect(res.filter.genre).toBe("Рок");

    const gone = reconcileHomeFilter({ genre: "Джаз", artists: [] }, { genres: [{ name: "Рок" }] });
    expect(gone.changed).toBe(true);
    expect(gone.filter.genre).toBe("");
  });

  it("keeps genre when the catalog has no genre data", () => {
    const res = reconcileHomeFilter({ genre: "Джаз", artists: [] }, { genres: [] });
    expect(res.changed).toBe(false);
    expect(res.filter.genre).toBe("Джаз");
  });

  it("drops removed artists and refreshes renamed ones", () => {
    const f = {
      genre: "",
      artists: [
        { key: "a", name: "Old A" },
        { key: "b", name: "B" },
        { key: "c", name: "C" },
      ],
    };
    const res = reconcileHomeFilter(f, {
      artists: [
        { key: "a", name: "New A" },
        { key: "c", name: "C" },
      ],
    });
    expect(res.changed).toBe(true);
    expect(res.filter.artists).toEqual([
      { key: "a", name: "New A" },
      { key: "c", name: "C" },
    ]);
    expect(f.artists.length).toBe(3);
  });

  it("keeps artists when the catalog has no artist data and reports no change for stable data", () => {
    const artists = [{ key: "a", name: "A" }];
    const noData = reconcileHomeFilter({ genre: "", artists }, { artists: [] });
    expect(noData.changed).toBe(false);
    expect(noData.filter.artists).toEqual(artists);

    const stable = reconcileHomeFilter({ genre: "Рок", artists: [] }, { genres: [{ name: "Рок" }] });
    expect(stable.changed).toBe(false);
    expect(stable.filter.genre).toBe("Рок");
  });
});

describe("homeListDesc", () => {
  it("describes loading, error and empty states", () => {
    expect(homeListDesc(null, "Пока пусто")).toBe("Загружаю…");
    expect(homeListDesc({ error: true }, "Пока пусто")).toBe("Нет данных");
    expect(homeListDesc({ items: [] }, "Пока пусто")).toBe("Пока пусто");
    expect(homeListDesc({ items: [{ name: "" }] }, "Пока пусто")).toBe("Пока пусто");
  });

  it("lists first two names and the remaining count", () => {
    const list = { items: [{ name: "A" }, { name: "B" }, { name: "C" }], size: 5 };
    expect(homeListDesc(list, "Пока пусто")).toBe("A · B · и ещё 3");
    expect(homeListDesc({ items: [{ name: "A" }, { name: "B" }], size: 2 }, "Пока пусто")).toBe("A · B");
    expect(homeListDesc({ items: [{ name: "A" }] }, "Пока пусто")).toBe("A");
  });
});

describe("home filter messages", () => {
  const genre = { genre: "Рок", artists: [] };
  const one = { genre: "", artists: [{ key: "a", name: "A" }] };
  const two = { genre: "", artists: [{ key: "a", name: "A" }, { key: "b", name: "B" }] };
  const all = { genre: "", artists: [] };

  it("picks error messages", () => {
    expect(homePlayErrorForFilter(genre)).toBe("Не удалось включить жанр вперемешку");
    expect(homePlayErrorForFilter(one)).toBe("Не удалось включить артистов вперемешку");
    expect(homePlayErrorForFilter(all)).toBe("Не удалось включить все треки вперемешку");
  });

  it("picks success messages", () => {
    expect(homePlayOkForFilter(genre)).toBe("Жанр Рок - вперемешку");
    expect(homePlayOkForFilter(one)).toBe("Треки артиста A - вперемешку");
    expect(homePlayOkForFilter(two)).toBe("Треки выбранных артистов - вперемешку");
    expect(homePlayOkForFilter(all)).toBe("Вся медиатека - вперемешку");
  });

  it("keeps the storage key stable", () => {
    expect(HOME_FILTER_KEY).toBe("hiby_home_filter_v1");
  });
});
