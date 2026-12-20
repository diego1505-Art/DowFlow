import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mkdtemp, readFile, rm, stat, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";

const electron = vi.hoisted(() => {
  const state = {
    handlers: new Map<string, (...args: unknown[]) => unknown>(),
    showSaveDialog: vi.fn(),
    showOpenDialog: vi.fn(),
    getPath: vi.fn(() => ""),
    fromWebContents: vi.fn(() => null),
  };
  const module = {
    ipcMain: {
      handle: (channel: string, handler: (...args: unknown[]) => unknown) => {
        state.handlers.set(channel, handler);
      },
      on: vi.fn(),
    },
    shell: { openExternal: vi.fn() },
    app: {
      getPath: (...args: unknown[]) =>
        (state.getPath as (...a: unknown[]) => unknown)(...args),
    },
    dialog: {
      showSaveDialog: (...args: unknown[]) =>
        (state.showSaveDialog as (...a: unknown[]) => unknown)(...args),
      showOpenDialog: (...args: unknown[]) =>
        (state.showOpenDialog as (...a: unknown[]) => unknown)(...args),
    },
    BrowserWindow: {
      fromWebContents: (...args: unknown[]) =>
        (state.fromWebContents as (...a: unknown[]) => unknown)(...args),
    },
  };
  return { ...state, module };
});

const dowflowBackend = vi.hoisted(() => ({
  findDowflowMusicFolder: vi.fn(),
}));

vi.mock("./dowflow-backend.js", () => ({
  findDowflowMusicFolder: dowflowBackend.findDowflowMusicFolder,
}));

vi.mock("electron", () => electron.module);

import {
  ensureJsonExtension,
  MAX_PLAYLIST_JSON_BYTES,
  readPlaylistJsonFile,
  sanitizeJsonFileName,
  setupPlaylistFiles,
  writePlaylistJsonFile,
} from "./playlist-files";

const trustedEvent = {
  senderFrame: { url: "file:///app/index.html" },
  sender: {},
} as never;

describe("playlist files", () => {
  let tempDir = "";

  beforeEach(async () => {
    vi.clearAllMocks();
    vi.stubEnv("VITE_DEV_SERVER_URL", "");
    electron.handlers.clear();
    electron.getPath.mockReturnValue(os.tmpdir());
    dowflowBackend.findDowflowMusicFolder.mockResolvedValue(null);
    tempDir = await mkdtemp(path.join(os.tmpdir(), "liner-playlist-test-"));
    setupPlaylistFiles();
  });

  afterEach(async () => {
    vi.unstubAllEnvs();
    if (tempDir) await rm(tempDir, { recursive: true, force: true });
  });

  it("sanitizes file names and always keeps one .json extension", () => {
    expect(sanitizeJsonFileName("Rock: best / hits?")).toBe(
      "Rock best hits.json",
    );
    expect(sanitizeJsonFileName("Ma playlist.json")).toBe("Ma playlist.json");
    expect(sanitizeJsonFileName("  ")).toBe("playlist.json");
    expect(sanitizeJsonFileName("NUL")).toBe("NUL-playlist.json");
    expect(ensureJsonExtension("C:\\tmp\\mix")).toBe("C:\\tmp\\mix.json");
    expect(ensureJsonExtension("C:\\tmp\\mix.JSON")).toBe("C:\\tmp\\mix.JSON");
  });

  it("reads and writes playlist JSON files with a size limit", async () => {
    const file = path.join(tempDir, "mix.json");
    await writePlaylistJsonFile(file, '{"format":"dowflow-playlist"}');
    await expect(readPlaylistJsonFile(file)).resolves.toEqual({
      name: "mix.json",
      content: '{"format":"dowflow-playlist"}',
    });

    const huge = path.join(tempDir, "huge.json");
    await writeFile(huge, Buffer.alloc(MAX_PLAYLIST_JSON_BYTES + 1, 0x20));
    await expect(readPlaylistJsonFile(huge)).rejects.toThrow(
      "File is too large.",
    );
  });

  it("saves through the native dialog and adds .json when missing", async () => {
    const save = electron.handlers.get("playlist:save-json");
    expect(save).toBeDefined();
    const targetWithoutExtension = path.join(tempDir, "Ma playlist");
    electron.showSaveDialog.mockResolvedValue({
      canceled: false,
      filePath: targetWithoutExtension,
    });
    const content = '{"format":"dowflow-playlist","version":1,"tracks":[]}\n';

    const result = await save!(trustedEvent, {
      suggestedName: "Ma playlist.json",
      content,
    });

    expect(result).toEqual({
      success: true,
      path: `${targetWithoutExtension}.json`,
    });
    expect(await readFile(`${targetWithoutExtension}.json`, "utf8")).toBe(
      content,
    );
    const options = electron.showSaveDialog.mock.calls[0][0] as {
      defaultPath?: string;
      filters?: unknown;
    };
    expect(options.defaultPath).toBe(
      path.join(os.tmpdir(), "dowflow-download", "Ma playlist.json"),
    );
  });

  it("offers DowFlow's download folder for the JSON export", async () => {
    const folder = path.join(tempDir, "custom-root", "dowflow-download");
    dowflowBackend.findDowflowMusicFolder.mockResolvedValue(folder);
    const save = electron.handlers.get("playlist:save-json")!;
    electron.showSaveDialog.mockResolvedValue({ canceled: true, filePath: "" });

    await save(trustedEvent, { suggestedName: "mix.json", content: "{}" });

    const options = electron.showSaveDialog.mock.calls[0][0] as {
      defaultPath?: string;
    };
    expect(options.defaultPath).toBe(path.join(folder, "mix.json"));
    expect((await stat(folder)).isDirectory()).toBe(true);
  });

  it("returns cancelled when the save dialog is closed", async () => {
    electron.showSaveDialog.mockResolvedValue({
      canceled: true,
      filePath: "",
    });
    const save = electron.handlers.get("playlist:save-json")!;
    await expect(
      save(trustedEvent, { suggestedName: "mix.json", content: "{}" }),
    ).resolves.toEqual({ success: false, cancelled: true });
  });

  it("rejects empty or oversized save payloads", async () => {
    const save = electron.handlers.get("playlist:save-json")!;
    await expect(
      save(trustedEvent, { suggestedName: "x.json", content: "" }),
    ).resolves.toMatchObject({ success: false });
    expect(electron.showSaveDialog).not.toHaveBeenCalled();
  });

  it("picks a playlist JSON file through the native dialog", async () => {
    const file = path.join(tempDir, "Shared.json");
    const content = '{"format":"dowflow-playlist","version":1,"tracks":[]}';
    await writeFile(file, content, "utf8");
    electron.showOpenDialog.mockResolvedValue({
      canceled: false,
      filePaths: [file],
    });
    const pick = electron.handlers.get("playlist:pick-json")!;

    await expect(pick(trustedEvent)).resolves.toEqual({
      success: true,
      name: "Shared.json",
      content,
    });

    electron.showOpenDialog.mockResolvedValue({
      canceled: true,
      filePaths: [],
    });
    await expect(pick(trustedEvent)).resolves.toEqual({
      success: false,
      cancelled: true,
    });
  });
});
