import { describe, expect, it } from "vitest";
import { ROOT_FILES } from "../src/constants.js";
import { catOf, childUri, fileChildUri, isAudioFile, isFiles, songsUriForCard, trackFormat } from "../src/uris.js";

describe("URI predicates", () => {
  it("extracts the category and detects files", () => {
    expect(catOf("2#1@[06]foo")).toBe("06");
    expect(catOf("1#0@[05]")).toBe("05");
    expect(isFiles(ROOT_FILES + "Music")).toBe(true);
    expect(isFiles("2#1@[05]Album")).toBe(false);
  });

  it("detects audio files by data type", () => {
    expect(isAudioFile({ data: 80 })).toBe(true);
    expect(isAudioFile({ data: 81 })).toBe(true);
    expect(isAudioFile({ data: 1 })).toBe(false);
    expect(isAudioFile({})).toBe(false);
  });
});

describe("fileChildUri", () => {
  it("appends folder names to the files root", () => {
    expect(fileChildUri(ROOT_FILES, { name: "Music" })).toBe(ROOT_FILES + "Music");
  });

  it("normalizes Windows paths from the uuid", () => {
    const it = { name: "Rock", uuid: "<path>C:/Music/Rock*<cue_id>1</cue_id>" };
    expect(fileChildUri(ROOT_FILES + "Music\\", it)).toBe(`${ROOT_FILES}C\\Music\\Rock\\`);
  });

  it("falls back to the raw uuid and handles drive prefixes", () => {
    expect(fileChildUri("x", { name: "a", uuid: "D:/Songs" })).toBe(`${ROOT_FILES}D\\Songs\\`);
    expect(fileChildUri("x", { name: "a", uuid: "plain" })).toBe(`${ROOT_FILES}plain\\`);
    expect(fileChildUri("x", { name: "a" })).toBe(ROOT_FILES);
  });
});

describe("childUri", () => {
  it("navigates search suggestion URIs into list URIs", () => {
    expect(childUri("3#0@[07]рок@[03]", { name: "Кино" })).toBe("3#0@[03]Кино@[05]");
    expect(childUri("3#0@[07]рок@[04]", { name: "Рок" })).toBe("3#0@[04]Рок@[05]");
    expect(childUri("3#0@[07]рок@[05]", { name: "Группа крови" })).toBe("2#1@[05]Группа крови");
  });

  it("descends from root categories", () => {
    expect(childUri("1#0@[03]", { name: "Кино" })).toBe("3#0@[03]Кино@[05]");
    expect(childUri("1#0@[04]", { name: "Рок" })).toBe("3#0@[04]Рок@[05]");
    expect(childUri("1#0@[05]", { name: "Группа крови" })).toBe("2#1@[05]Группа крови");
  });

  it("increments the level for plain lists", () => {
    expect(childUri("2#1@[05]Группа крови", { name: "Песня" })).toBe("3#1@[05]Группа кровиПесня");
  });

  it("delegates file URIs to fileChildUri", () => {
    expect(childUri(ROOT_FILES, { name: "Music" })).toBe(ROOT_FILES + "Music");
  });
});

describe("songsUriForCard", () => {
  it("rejects files and list-of-lists cards", () => {
    expect(songsUriForCard({ uri: ROOT_FILES }, { name: "Music" })).toBeNull();
    expect(songsUriForCard({ uri: "1#0@[03]" }, { name: "Кино" })).toBeNull();
    expect(songsUriForCard({ uri: "1#0@[04]" }, { name: "Рок" })).toBeNull();
  });

  it("returns song-list URIs for playable cards", () => {
    expect(songsUriForCard({ uri: "1#0@[05]" }, { name: "Группа крови" })).toBe("2#1@[05]Группа крови");
  });
});

describe("trackFormat", () => {
  it("extracts the extension before cue_id", () => {
    expect(trackFormat("C:\\Music\\song.flac<cue_id>1</cue_id>")).toBe("FLAC");
    expect(trackFormat("<path>a.mp3<cue_id>")).toBe("MP3");
    expect(trackFormat("no extension here")).toBe("");
    expect(trackFormat(null)).toBe("");
  });
});
