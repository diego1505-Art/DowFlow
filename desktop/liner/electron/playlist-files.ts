import { mkdir, readFile, stat, writeFile } from "node:fs/promises";
import path from "node:path";
import { app, BrowserWindow, dialog } from "electron";
import type { OpenDialogOptions, SaveDialogOptions } from "electron";
import { findDowflowMusicFolder } from "./dowflow-backend.js";
import { handleTrusted } from "./ipc-guard.js";

export const MAX_PLAYLIST_JSON_BYTES = 10 * 1024 * 1024;

export interface PlaylistSaveJsonResult {
  success: boolean;
  cancelled?: boolean;
  path?: string;
  error?: string;
}

export interface PlaylistPickJsonResult {
  success: boolean;
  cancelled?: boolean;
  name?: string;
  content?: string;
  error?: string;
}

function replaceForbiddenFileNameChars(value: string): string {
  let result = "";
  for (const char of value) {
    const code = char.charCodeAt(0);
    result +=
      code < 32 || code === 127 || '<>:"/\\|?*'.includes(char) ? " " : char;
  }
  return result;
}

export function sanitizeJsonFileName(value: unknown): string {
  const raw = typeof value === "string" ? value : "";
  let base = replaceForbiddenFileNameChars(raw)
    .replace(/\s+/g, " ")
    .replace(/^[.\s]+|[.\s]+$/g, "")
    .slice(0, 100)
    .trim();
  if (!base) base = "playlist";
  if (/^(con|prn|aux|nul|com[1-9]|lpt[1-9])$/i.test(base)) {
    base = `${base}-playlist`;
  }
  return /\.json$/i.test(base) ? base : `${base}.json`;
}

export function ensureJsonExtension(filePath: string): string {
  return /\.json$/i.test(filePath) ? filePath : `${filePath}.json`;
}

export async function readPlaylistJsonFile(
  source: string,
): Promise<{ name: string; content: string }> {
  const info = await stat(source);
  if (!info.isFile()) throw new Error("Not a file.");
  if (info.size > MAX_PLAYLIST_JSON_BYTES)
    throw new Error("File is too large.");
  const content = await readFile(source, "utf8");
  return { name: path.basename(source), content };
}

export async function writePlaylistJsonFile(
  target: string,
  content: string,
): Promise<void> {
  await writeFile(target, content, "utf8");
}

function failure(error: unknown): { success: false; error: string } {
  return {
    success: false,
    error: error instanceof Error ? error.message : String(error),
  };
}

function eventWindow(event: Electron.IpcMainInvokeEvent): BrowserWindow | null {
  return BrowserWindow.fromWebContents(event.sender);
}

/** DowFlow's download folder (`Downloads\dowflow-download`), or its fallback. */
async function exportFolder(): Promise<string> {
  let folder = await findDowflowMusicFolder();
  if (!folder) {
    try {
      folder = path.join(app.getPath("downloads"), "dowflow-download");
    } catch {
      return "";
    }
  }
  try {
    await mkdir(folder, { recursive: true });
  } catch {
    // The save dialog still lets the user choose another folder.
  }
  return folder;
}

export function setupPlaylistFiles(): void {
  handleTrusted(
    "playlist:save-json",
    async (event, payload: unknown): Promise<PlaylistSaveJsonResult> => {
      if (!payload || typeof payload !== "object") {
        return { success: false, error: "Invalid playlist file." };
      }
      const raw = payload as { suggestedName?: unknown; content?: unknown };
      if (
        typeof raw.content !== "string" ||
        raw.content.length === 0 ||
        Buffer.byteLength(raw.content, "utf8") > MAX_PLAYLIST_JSON_BYTES
      ) {
        return { success: false, error: "Invalid playlist file." };
      }
      const suggestedName = sanitizeJsonFileName(raw.suggestedName);
      const folder = await exportFolder();
      const defaultPath = folder
        ? path.join(folder, suggestedName)
        : suggestedName;
      const options: SaveDialogOptions = {
        title: "Partager la playlist",
        defaultPath,
        filters: [{ name: "Playlist JSON", extensions: ["json"] }],
      };
      try {
        const owner = eventWindow(event);
        const selection = owner
          ? await dialog.showSaveDialog(owner, options)
          : await dialog.showSaveDialog(options);
        if (selection.canceled || !selection.filePath) {
          return { success: false, cancelled: true };
        }
        const target = ensureJsonExtension(selection.filePath);
        await writePlaylistJsonFile(target, raw.content);
        return { success: true, path: target };
      } catch (error) {
        return failure(error);
      }
    },
  );

  handleTrusted(
    "playlist:pick-json",
    async (event): Promise<PlaylistPickJsonResult> => {
      const options: OpenDialogOptions = {
        title: "Importer une playlist",
        properties: ["openFile"],
        filters: [{ name: "Playlist DowFlow", extensions: ["json"] }],
      };
      try {
        const owner = eventWindow(event);
        const selection = owner
          ? await dialog.showOpenDialog(owner, options)
          : await dialog.showOpenDialog(options);
        const source = selection.filePaths[0];
        if (selection.canceled || !source) {
          return { success: false, cancelled: true };
        }
        const file = await readPlaylistJsonFile(source);
        return { success: true, name: file.name, content: file.content };
      } catch (error) {
        return failure(error);
      }
    },
  );
}
