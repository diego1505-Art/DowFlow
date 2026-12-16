import { describe, expect, it } from "vitest";
import type { Track } from "@/shared/types";
import {
  buildPlaylistFile,
  parsePlaylistFile,
  playlistJsonFileName,
  PlaylistFileError,
  serializePlaylistFile,
} from "./playlistFile";

const track = (overrides: Partial<Track> = {}): Track => ({
  id: "dQw4w9WgXcQ",
  title: "Never Gonna Give You Up",
  artists: "Rick Astley",
  artistId: "UCuAXFkgsw1L7xaCfnd5JJOw",
  artistList: [{ id: "UCuAXFkgsw1L7xaCfnd5JJOw", name: "Rick Astley" }],
  coverUrl: "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg",
  durationMs: 213_000,
  playCount: 0,
  ...overrides,
});

describe("playlist JSON files", () => {
  it("writes a readable DowFlow playlist with portable track fields", () => {
    const file = buildPlaylistFile({
      title: "  Mes favoris  ",
      description: "  À écouter  ",
      tracks: [
        track({
          playlistItemId: "local-item:1",
          addedAt: "2026-01-01T00:00:00.000Z",
          album: { id: "album-1", title: "Whenever You Need Somebody" },
          explicit: true,
          audioVariant: "music-video",
          releaseDate: "1987-11-12",
        }),
      ],
    });

    expect(file).toMatchObject({
      format: "dowflow-playlist",
      version: 1,
      title: "Mes favoris",
      description: "À écouter",
      tracks: [
        {
          id: "dQw4w9WgXcQ",
          title: "Never Gonna Give You Up",
          artists: "Rick Astley",
          artistId: "UCuAXFkgsw1L7xaCfnd5JJOw",
          artistList: [{ id: "UCuAXFkgsw1L7xaCfnd5JJOw", name: "Rick Astley" }],
          coverUrl: "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg",
          durationMs: 213_000,
          album: { id: "album-1", title: "Whenever You Need Somebody" },
          explicit: true,
          audioVariant: "music-video",
          releaseDate: "1987-11-12",
        },
      ],
    });
    expect(file.exportedAt).toMatch(/^\d{4}-\d{2}-\d{2}T/);
    expect(file.tracks[0]).not.toHaveProperty("playlistItemId");
    expect(file.tracks[0]).not.toHaveProperty("addedAt");
  });

  it("round-trips a playlist through its JSON text in the same order", () => {
    const original = {
      title: "Road trip",
      description: "Voiture",
      tracks: [
        track(),
        track({
          id: "abc12345678",
          title: "Second song",
          artists: "Artist A, Artist B",
          artistList: [{ id: "a1", name: "Artist A" }, { name: "Artist B" }],
          coverUrl: "",
          durationMs: 42_500,
        }),
      ],
    };

    const parsed = parsePlaylistFile(serializePlaylistFile(original));

    expect(parsed.title).toBe("Road trip");
    expect(parsed.description).toBe("Voiture");
    expect(parsed.tracks.map((item) => item.id)).toEqual([
      "dQw4w9WgXcQ",
      "abc12345678",
    ]);
    expect(parsed.tracks[1]).toMatchObject({
      title: "Second song",
      artists: "Artist A, Artist B",
      artistList: [{ id: "a1", name: "Artist A" }, { name: "Artist B" }],
      coverUrl: "",
      durationMs: 42_500,
      playCount: 0,
    });
  });

  it("accepts a BOM and contract-style artist and cover fields", () => {
    const parsed = parsePlaylistFile(
      `\uFEFF${JSON.stringify({
        format: "dowflow-playlist",
        version: 1,
        title: "Shared",
        tracks: [
          {
            id: "t1",
            title: "Song",
            artists: [{ id: "artist-1", name: "A" }, "B"],
            cover: { url: "https://img/t1.jpg" },
            durationMs: "120000",
          },
        ],
      })}`,
    );

    expect(parsed.title).toBe("Shared");
    expect(parsed.tracks[0]).toMatchObject({
      id: "t1",
      title: "Song",
      artists: "A, B",
      artistId: "artist-1",
      artistList: [{ id: "artist-1", name: "A" }, { name: "B" }],
      coverUrl: "https://img/t1.jpg",
      durationMs: 120_000,
    });
  });

  it("uses the fallback title when the file has none", () => {
    const parsed = parsePlaylistFile(
      JSON.stringify({
        format: "dowflow-playlist",
        version: 1,
        tracks: [],
      }),
      "Playlist importée",
    );
    expect(parsed.title).toBe("Playlist importée");
    expect(parsed.tracks).toEqual([]);
  });

  it("rejects invalid JSON and foreign files with distinct errors", () => {
    expect(() => parsePlaylistFile("{not json")).toThrow(PlaylistFileError);
    try {
      parsePlaylistFile("{not json");
    } catch (error) {
      expect((error as PlaylistFileError).code).toBe("invalid_json");
    }

    for (const content of [
      "[]",
      JSON.stringify({ format: "other", version: 1, tracks: [] }),
      JSON.stringify({ format: "dowflow-playlist", version: 2, tracks: [] }),
      JSON.stringify({ format: "dowflow-playlist", version: 1 }),
    ]) {
      try {
        parsePlaylistFile(content);
        expect.unreachable("should reject");
      } catch (error) {
        expect(error).toBeInstanceOf(PlaylistFileError);
        expect((error as PlaylistFileError).code).toBe("unsupported_format");
      }
    }
  });

  it("rejects a track without an id or a title", () => {
    for (const trackValue of [{ title: "No id" }, { id: "t1" }, null]) {
      try {
        parsePlaylistFile(
          JSON.stringify({
            format: "dowflow-playlist",
            version: 1,
            title: "Broken",
            tracks: [trackValue],
          }),
        );
        expect.unreachable("should reject");
      } catch (error) {
        expect(error).toBeInstanceOf(PlaylistFileError);
        expect((error as PlaylistFileError).code).toBe("invalid_track");
      }
    }
  });

  it("bounds oversized artist text and rejects oversized files", () => {
    const parsed = parsePlaylistFile(
      JSON.stringify({
        format: "dowflow-playlist",
        version: 1,
        tracks: [{ id: "t1", title: "Song", artists: "A".repeat(5000) }],
      }),
    );
    expect(parsed.tracks[0].artists).toHaveLength(1000);

    let tooLargeError: unknown;
    try {
      parsePlaylistFile(" ".repeat(10 * 1024 * 1024 + 1));
    } catch (error) {
      tooLargeError = error;
    }
    expect(tooLargeError).toBeInstanceOf(PlaylistFileError);
    expect((tooLargeError as PlaylistFileError).code).toBe(
      "unsupported_format",
    );
  });

  it("builds a safe .json filename from the playlist title", () => {
    expect(playlistJsonFileName('Rock: "best" / hits?')).toBe(
      "Rock best hits.json",
    );
    expect(playlistJsonFileName("  ")).toBe("playlist.json");
    expect(playlistJsonFileName("CON")).toBe("CON-playlist.json");
    expect(playlistJsonFileName("a".repeat(120))).toHaveLength(85);
    expect(playlistJsonFileName("Mix.json")).toBe("Mix.json.json");
  });
});
