import { describe, expect, it } from "vitest";
import { HOME_VIEW, MODES, NAV, navIndexOf, QUEUE_VIEW, ROOT_FILES, SETTINGS_VIEW } from "../src/constants.js";

describe("navigation constants", () => {
  it("exposes view ids and modes", () => {
    expect(HOME_VIEW).toBe("home");
    expect(QUEUE_VIEW).toBe("queue");
    expect(SETTINGS_VIEW).toBe("settings");
    expect(ROOT_FILES).toBe("2#0@[06]\\");
    expect(Object.keys(MODES)).toEqual(["1", "2", "3", "4"]);
  });

  it("finds nav entries by URI", () => {
    expect(navIndexOf(HOME_VIEW)).toBe(0);
    expect(navIndexOf("1#0@[05]")).toBeGreaterThan(0);
    expect(navIndexOf("1#0@[05]")).toBe(NAV.findIndex((n) => n[1] === "1#0@[05]"));
    expect(navIndexOf("nope")).toBe(-1);
  });
});
