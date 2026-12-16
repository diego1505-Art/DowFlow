import { afterEach, describe, expect, it, vi } from "vitest";
import { pickPlaylistJsonFile, savePlaylistJsonFile } from "./playlistShare";

const track = {
  id: "t1",
  title: "Song",
  artists: "Artist",
  coverUrl: "",
  durationMs: 1000,
  playCount: 0,
};

afterEach(() => {
  Reflect.deleteProperty(window, "linerElectron");
  vi.restoreAllMocks();
});

describe("playlist file sharing", () => {
  it("asks Electron to save the playlist as a JSON file", async () => {
    const playlistSaveJson = vi.fn().mockResolvedValue({
      success: true,
      path: "C:\\Users\\me\\Music\\Ma playlist.json",
    });
    (window as unknown as { linerElectron: unknown }).linerElectron = {
      playlistSaveJson,
    };

    const result = await savePlaylistJsonFile({
      title: "Ma playlist",
      description: "Cool",
      tracks: [track],
    });

    expect(result).toEqual({
      status: "saved",
      fileName: "Ma playlist.json",
      path: "C:\\Users\\me\\Music\\Ma playlist.json",
    });
    expect(playlistSaveJson).toHaveBeenCalledTimes(1);
    const payload = playlistSaveJson.mock.calls[0][0];
    expect(payload.suggestedName).toBe("Ma playlist.json");
    expect(JSON.parse(payload.content)).toMatchObject({
      format: "dowflow-playlist",
      version: 1,
      title: "Ma playlist",
      description: "Cool",
      tracks: [{ id: "t1", title: "Song", artists: "Artist" }],
    });
  });

  it("reports a cancelled save without creating a file", async () => {
    (window as unknown as { linerElectron: unknown }).linerElectron = {
      playlistSaveJson: vi
        .fn()
        .mockResolvedValue({ success: false, cancelled: true }),
    };

    await expect(
      savePlaylistJsonFile({ title: "Mix", tracks: [] }),
    ).resolves.toEqual({ status: "cancelled" });
  });

  it("reports save errors", async () => {
    (window as unknown as { linerElectron: unknown }).linerElectron = {
      playlistSaveJson: vi
        .fn()
        .mockResolvedValue({ success: false, error: "Disk full" }),
    };

    await expect(
      savePlaylistJsonFile({ title: "Mix", tracks: [track] }),
    ).resolves.toEqual({ status: "error", error: "Disk full" });
  });

  it("asks Electron to pick and read a playlist JSON file", async () => {
    const playlistPickJson = vi.fn().mockResolvedValue({
      success: true,
      name: "Ma playlist.json",
      content: '{"format":"dowflow-playlist","version":1,"tracks":[]}',
    });
    (window as unknown as { linerElectron: unknown }).linerElectron = {
      playlistPickJson,
    };

    await expect(pickPlaylistJsonFile()).resolves.toEqual({
      status: "picked",
      name: "Ma playlist.json",
      content: '{"format":"dowflow-playlist","version":1,"tracks":[]}',
    });
    expect(playlistPickJson).toHaveBeenCalledTimes(1);
  });

  it("handles cancelled and failed picks", async () => {
    (window as unknown as { linerElectron: unknown }).linerElectron = {
      playlistPickJson: vi
        .fn()
        .mockResolvedValue({ success: false, cancelled: true }),
    };
    await expect(pickPlaylistJsonFile()).resolves.toEqual({
      status: "cancelled",
    });

    (window as unknown as { linerElectron: unknown }).linerElectron = {
      playlistPickJson: vi
        .fn()
        .mockResolvedValue({ success: false, error: "File is too large." }),
    };
    await expect(pickPlaylistJsonFile()).resolves.toEqual({
      status: "error",
      error: "File is too large.",
    });
  });
});
