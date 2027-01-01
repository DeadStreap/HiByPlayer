import { describe, expect, it } from "vitest";
import {
  artStyle,
  clampNum,
  ext,
  fmtRate,
  fmtTime,
  formatBadge,
  hueOf,
  normText,
  plural,
  primaryArtistName,
  volText,
} from "../src/format.js";

describe("fmtTime", () => {
  it("formats minutes and hours", () => {
    expect(fmtTime(0)).toBe("0:00");
    expect(fmtTime(59999)).toBe("0:59");
    expect(fmtTime(61000)).toBe("1:01");
    expect(fmtTime(3600000)).toBe("1:00:00");
    expect(fmtTime(3661000)).toBe("1:01:01");
  });

  it("falls back to 0:00 for negative or invalid values", () => {
    expect(fmtTime(-5)).toBe("0:00");
    expect(fmtTime(null)).toBe("0:00");
    expect(fmtTime(undefined)).toBe("0:00");
  });
});

describe("fmtRate", () => {
  it("prints integer and fractional kHz", () => {
    expect(fmtRate(0)).toBe("");
    expect(fmtRate(48000)).toBe("48 кГц");
    expect(fmtRate(44100)).toBe("44.1 кГц");
    expect(fmtRate(96000)).toBe("96 кГц");
  });
});

describe("volText", () => {
  it("formats volume percent", () => {
    expect(volText(null, 100)).toBe("-");
    expect(volText(50, 100)).toBe("50%");
    expect(volText(30, 120)).toBe("25%");
    expect(volText(0, 100)).toBe("0%");
    expect(volText(42, 0)).toBe("42%");
  });
});

describe("ext", () => {
  it("extracts uppercase extension", () => {
    expect(ext("music/foo.flac")).toBe("FLAC");
    expect(ext("a.tar.gz")).toBe("GZ");
    expect(ext("noext")).toBe("");
    expect(ext(null)).toBe("");
  });
});

describe("hueOf and artStyle", () => {
  it("is deterministic and handles empty names", () => {
    expect(hueOf("Кино")).toBe(hueOf("Кино"));
    expect(hueOf("Кино")).toBeGreaterThanOrEqual(0);
    expect(hueOf("Кино")).toBeLessThan(360);
    const style = artStyle("");
    expect(style).toBe(artStyle("♪"));
    expect(style.startsWith("background:linear-gradient(135deg,hsl(")).toBe(true);
  });
});

describe("clampNum", () => {
  it("clamps values to the range", () => {
    expect(clampNum(5, 0, 10)).toBe(5);
    expect(clampNum(-1, 0, 10)).toBe(0);
    expect(clampNum(20, 0, 10)).toBe(10);
  });
});

describe("formatBadge", () => {
  it("joins format, bit depth and sample rate", () => {
    expect(formatBadge({ path: "x/song.FLAC", sample_bits: 24, sample_rate: 96000 })).toBe("FLAC · 24 бит · 96 кГц");
    expect(formatBadge({ path: "x/song.mp3" })).toBe("MP3");
    expect(formatBadge({})).toBe("");
  });
});

describe("normText and primaryArtistName", () => {
  it("normalizes text for comparisons", () => {
    expect(normText("  Привет  ")).toBe("привет");
    expect(normText(null)).toBe("");
  });

  it("extracts the primary artist from collaborations", () => {
    expect(primaryArtistName("Кино")).toBe("Кино");
    expect(primaryArtistName("A, B")).toBe("A");
    expect(primaryArtistName("A feat. B")).toBe("A");
    expect(primaryArtistName("A ft. B")).toBe("A");
    expect(primaryArtistName("AC/DC")).toBe("AC/DC");
    expect(primaryArtistName("")).toBe("");
  });
});

describe("plural", () => {
  const forms = ["трек", "трека", "треков"];
  it("follows Russian plural rules", () => {
    expect(plural(1, ...forms)).toBe("трек");
    expect(plural(2, ...forms)).toBe("трека");
    expect(plural(4, ...forms)).toBe("трека");
    expect(plural(5, ...forms)).toBe("треков");
    expect(plural(11, ...forms)).toBe("треков");
    expect(plural(12, ...forms)).toBe("треков");
    expect(plural(14, ...forms)).toBe("треков");
    expect(plural(21, ...forms)).toBe("трек");
    expect(plural(22, ...forms)).toBe("трека");
    expect(plural(25, ...forms)).toBe("треков");
    expect(plural(111, ...forms)).toBe("треков");
    expect(plural(0, ...forms)).toBe("треков");
  });
});
