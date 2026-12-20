// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Track } from "@/shared/types";

const track = (id: string, title = id): Track => ({
  id,
  title,
  artists: "Artist",
  coverUrl: `https://img/${id}`,
  durationMs: 1000,
  playCount: 0,
});

beforeEach(() => {
  window.localStorage.clear();
  vi.resetModules();
});

describe("local likes", () => {
  it("keeps a like across module reloads", async () => {
    const likes = await import("./likes");
    likes.addLocalLike(track("a", "Song A"));

    expect(likes.getLocalLikes().map((item) => item.id)).toEqual(["a"]);

    vi.resetModules();
    const reloaded = await import("./likes");
    expect(reloaded.getLocalLikes().map((item) => item.id)).toEqual(["a"]);
    expect(reloaded.isLocalTrackLiked("a")).toBe(true);
  });

  it("removes an unlike and keeps the newest first", async () => {
    const likes = await import("./likes");
    likes.addLocalLike(track("a"));
    likes.addLocalLike(track("b"));
    likes.addLocalLike(track("a"));

    expect(likes.getLocalLikes().map((item) => item.id)).toEqual(["a", "b"]);
    likes.removeLocalLike("a");
    expect(likes.getLocalLikes().map((item) => item.id)).toEqual(["b"]);
  });
});

describe("local saved collections", () => {
  it("keeps an album, artist or playlist across module reloads", async () => {
    const saved = await import("./savedCollections");
    saved.saveLocalCollection("artist", "a1", { name: "SZA", title: "SZA" });
    saved.saveLocalCollection("album", "b1", { title: "SOS" });
    saved.saveLocalCollection("artist", "a1", { name: "SZA", title: "SZA" });

    expect(
      saved.getLocalSavedCollections("artist").map((entry) => entry.id),
    ).toEqual(["a1"]);
    expect(saved.getLocalSavedCollections("playlist")).toEqual([]);

    vi.resetModules();
    const reloaded = await import("./savedCollections");
    expect(
      reloaded
        .getLocalSavedCollections("album")
        .map((entry) => entry.snapshot.title),
    ).toEqual(["SOS"]);

    reloaded.removeLocalCollection("artist", "a1");
    expect(reloaded.getLocalSavedCollections("artist")).toEqual([]);
  });

  it("does not claim success when storage is full", async () => {
    const saved = await import("./savedCollections");
    const setItem = vi
      .spyOn(Storage.prototype, "setItem")
      .mockImplementation(() => {
        throw new Error("QuotaExceededError");
      });

    expect(() =>
      saved.saveLocalCollection("artist", "a1", { name: "SZA" }),
    ).toThrow(/Could not save/);
    expect(saved.getLocalSavedCollections("artist")).toHaveLength(0);
    setItem.mockRestore();
  });
});

describe("local playlists", () => {
  it("creates a playlist and adds playable tracks", async () => {
    const playlists = await import("./playlists");
    const created = playlists.createLocalPlaylist("My mix", "Local only");

    expect(playlists.isLocalPlaylistId(created.id)).toBe(true);
    playlists.addLocalPlaylistTrack(created.id, track("a"));
    playlists.addLocalPlaylistTrack(created.id, track("b"));

    const summary = playlists.getLocalPlaylistSummaries()[0];
    expect(summary.title).toBe("My mix");
    expect(summary.trackCount).toBe(2);
    expect(summary.coverUrls).toEqual(["https://img/a", "https://img/b"]);

    const detail = playlists.getLocalPlaylist(created.id);
    expect(detail?.tracks.map((item) => item.id)).toEqual(["a", "b"]);
    expect(detail?.tracks[0].playlistItemId).toBeTruthy();
  });

  it("renames, reorders, removes tracks and deletes the playlist", async () => {
    const playlists = await import("./playlists");
    const created = playlists.createLocalPlaylist("My mix");
    playlists.addLocalPlaylistTrack(created.id, track("a"));
    playlists.addLocalPlaylistTrack(created.id, track("b"));

    const detail = playlists.getLocalPlaylist(created.id)!;
    const firstItem = detail.tracks[0].playlistItemId!;
    playlists.moveLocalPlaylistTrack(created.id, firstItem, null);
    expect(
      playlists.getLocalPlaylist(created.id)?.tracks.map((item) => item.id),
    ).toEqual(["b", "a"]);

    playlists.updateLocalPlaylist(created.id, { title: "Renamed" });
    expect(playlists.getLocalPlaylist(created.id)?.title).toBe("Renamed");

    playlists.removeLocalPlaylistTrack(created.id, firstItem);
    expect(playlists.getLocalPlaylist(created.id)?.tracks).toHaveLength(1);

    playlists.deleteLocalPlaylist(created.id);
    expect(playlists.getLocalPlaylists()).toHaveLength(0);
  });

  it("imports a shared playlist as a local playlist in one save", async () => {
    const playlists = await import("./playlists");
    const imported = playlists.importLocalPlaylist({
      title: "  Shared mix  ",
      description: "From a JSON file",
      tracks: [track("a", "Song A"), track("b", "Song B")],
    });

    expect(playlists.isLocalPlaylistId(imported.id)).toBe(true);
    expect(imported.title).toBe("Shared mix");
    expect(imported.description).toBe("From a JSON file");
    expect(imported.tracks.map((item) => item.id)).toEqual(["a", "b"]);
    expect(
      imported.tracks.every((item) =>
        item.playlistItemId?.startsWith("local-item:"),
      ),
    ).toBe(true);

    const second = playlists.importLocalPlaylist({
      title: "Shared mix",
      tracks: [track("a", "Song A")],
    });
    expect(second.id).not.toBe(imported.id);

    vi.resetModules();
    const reloaded = await import("./playlists");
    expect(reloaded.getLocalPlaylist(second.id)?.tracks[0].id).toBe("a");
    expect(
      reloaded.getLocalPlaylistSummaries().map((item) => item.title),
    ).toContain("Shared mix");
  });

  it("imports the pending track in the same save", async () => {
    const playlists = await import("./playlists");
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    const imported = playlists.importLocalPlaylist({
      title: "Shared mix",
      tracks: [track("a", "Song A")],
      pendingTrack: track("b", "Song B"),
    });

    expect(imported.tracks.map((item) => item.id)).toEqual(["a", "b"]);
    expect(setItem).toHaveBeenCalledTimes(1);
    setItem.mockRestore();
  });

  it("does not claim success when storage is full", async () => {
    const playlists = await import("./playlists");
    const setItem = vi
      .spyOn(Storage.prototype, "setItem")
      .mockImplementation(() => {
        throw new Error("QuotaExceededError");
      });

    expect(() =>
      playlists.importLocalPlaylist({
        title: "Too big",
        tracks: [track("a", "Song A")],
      }),
    ).toThrow(/Could not save/);
    expect(playlists.getLocalPlaylists()).toHaveLength(0);
    setItem.mockRestore();
  });
});
