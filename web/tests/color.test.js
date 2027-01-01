import { describe, expect, it } from "vitest";
import {
  accentVarsFor,
  contrastRatio,
  hexToRgb,
  hslToRgb,
  paintAccentVars,
  relLuminance,
  rgbToHsl,
} from "../src/color.js";

const ACCENT_KEYS = ["--accent", "--accent-hover", "--accent-soft", "--accent-glow", "--on-accent"];

function parseRgb(value) {
  const m = /^rgb\((\d+),(\d+),(\d+)\)$/.exec(value);
  if (!m) throw new Error(`not rgb: ${value}`);
  return [+m[1], +m[2], +m[3]];
}

describe("hexToRgb", () => {
  it("parses 6-digit hex with or without #", () => {
    expect(hexToRgb("#ffffff")).toEqual([255, 255, 255]);
    expect(hexToRgb("336699")).toEqual([51, 102, 153]);
    expect(hexToRgb(" #000000 ")).toEqual([0, 0, 0]);
  });

  it("returns black for invalid input", () => {
    expect(hexToRgb("#fff")).toEqual([0, 0, 0]);
    expect(hexToRgb("")).toEqual([0, 0, 0]);
    expect(hexToRgb(null)).toEqual([0, 0, 0]);
  });
});

describe("HSL conversions", () => {
  it("converts primaries to HSL", () => {
    expect(rgbToHsl(255, 0, 0)).toEqual([0, 1, 0.5]);
    expect(rgbToHsl(0, 255, 0)).toEqual([120, 1, 0.5]);
    expect(rgbToHsl(0, 0, 255)).toEqual([240, 1, 0.5]);
    expect(rgbToHsl(128, 128, 128)[1]).toBe(0);
  });

  it("round-trips RGB through HSL", () => {
    for (const rgb of [
      [12, 34, 56],
      [200, 120, 40],
      [90, 180, 240],
      [255, 255, 255],
      [0, 0, 0],
    ]) {
      const [h, s, l] = rgbToHsl(...rgb);
      expect(hslToRgb(h, s, l)).toEqual(rgb);
    }
  });

  it("wraps hue outside 0..360", () => {
    expect(hslToRgb(360, 1, 0.5)).toEqual([255, 0, 0]);
    expect(hslToRgb(-120, 1, 0.5)).toEqual([0, 0, 255]);
  });
});

describe("luminance and contrast", () => {
  it("computes relative luminance", () => {
    expect(relLuminance([255, 255, 255])).toBeCloseTo(1, 5);
    expect(relLuminance([0, 0, 0])).toBe(0);
  });

  it("computes WCAG contrast ratio symmetrically", () => {
    expect(contrastRatio([255, 255, 255], [0, 0, 0])).toBeCloseTo(21, 5);
    expect(contrastRatio([0, 0, 0], [255, 255, 255])).toBeCloseTo(21, 5);
    expect(contrastRatio([100, 100, 100], [100, 100, 100])).toBeCloseTo(1, 5);
  });
});

describe("accentVarsFor", () => {
  const base = { hLight: 220, sLight: 0.7, lLight: 0.5, hDark: 220, sDark: 0.7, lDark: 0.5 };

  it("returns all accent variables readable on the theme surface", () => {
    const light = accentVarsFor(base, "light");
    expect(Object.keys(light).sort()).toEqual([...ACCENT_KEYS].sort());
    expect(contrastRatio(parseRgb(light["--accent"]), [255, 255, 255])).toBeGreaterThanOrEqual(4.5);
    expect(light["--accent-soft"]).toMatch(/,0\.12\)$/);
    expect(light["--accent-glow"]).toMatch(/,0\.32\)$/);
    expect(["#ffffff", "#101012"]).toContain(light["--on-accent"]);

    const dark = accentVarsFor(base, "dark");
    expect(contrastRatio(parseRgb(dark["--accent"]), [28, 28, 30])).toBeGreaterThanOrEqual(4.5);
    expect(dark["--accent-soft"]).toMatch(/,0\.2\)$/);
    expect(dark["--accent-glow"]).toMatch(/,0\.38\)$/);
  });

  it("clamps saturation and lightness to the palette range", () => {
    const vivid = accentVarsFor({ hLight: 0, sLight: 3, lLight: 1, hDark: 0, sDark: 0, lDark: 0 }, "light");
    expect(vivid["--accent"]).toMatch(/^rgb\(/);
    const dark = accentVarsFor({ hLight: 0, sLight: 3, lLight: 1, hDark: 0, sDark: 0, lDark: 0 }, "dark");
    expect(dark["--accent"]).toMatch(/^rgb\(/);
  });
});

describe("paintAccentVars", () => {
  it("sets and removes accent variables", () => {
    const props = new Map();
    const el = {
      style: {
        setProperty: (k, v) => props.set(k, v),
        removeProperty: (k) => props.delete(k),
      },
    };
    const vars = Object.fromEntries(ACCENT_KEYS.map((k) => [k, `val-${k}`]));
    paintAccentVars(el, vars);
    expect(props.size).toBe(ACCENT_KEYS.length);
    for (const k of ACCENT_KEYS) expect(props.get(k)).toBe(`val-${k}`);
    paintAccentVars(el, null);
    expect(props.size).toBe(0);
  });
});
