import {
  playlistJsonFileName,
  serializePlaylistFile,
  type PlaylistFileInput,
} from "./playlistFile";

const MAX_BROWSER_FILE_BYTES = 10 * 1024 * 1024;

export type SavePlaylistJsonResult =
  | { status: "saved"; fileName: string; path?: string }
  | { status: "cancelled" }
  | { status: "error"; error?: string };

export type PickPlaylistJsonResult =
  | { status: "picked"; name: string; content: string }
  | { status: "cancelled" }
  | { status: "error"; error?: string };

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function fileNameFromPath(filePath: string): string {
  const parts = filePath.split(/[\\/]/);
  return parts[parts.length - 1] || filePath;
}

export async function savePlaylistJsonFile(
  playlist: PlaylistFileInput,
): Promise<SavePlaylistJsonResult> {
  const suggestedName = playlistJsonFileName(playlist.title);
  let content: string;
  try {
    content = serializePlaylistFile(playlist);
  } catch (error) {
    return { status: "error", error: errorText(error) };
  }

  const bridge =
    typeof window !== "undefined" ? window.linerElectron : undefined;
  if (bridge?.playlistSaveJson) {
    try {
      const result = await bridge.playlistSaveJson({
        suggestedName,
        content,
      });
      if (result.cancelled) return { status: "cancelled" };
      if (result.success) {
        return {
          status: "saved",
          fileName: result.path ? fileNameFromPath(result.path) : suggestedName,
          ...(result.path ? { path: result.path } : {}),
        };
      }
      return { status: "error", error: result.error };
    } catch (error) {
      return { status: "error", error: errorText(error) };
    }
  }

  // Browser mode (no Electron bridge): download the same JSON file.
  try {
    if (
      typeof document === "undefined" ||
      typeof URL.createObjectURL !== "function"
    ) {
      return { status: "error", error: "File save is unavailable." };
    }
    const blob = new Blob([content], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = suggestedName;
    anchor.style.display = "none";
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    return { status: "saved", fileName: suggestedName };
  } catch (error) {
    return { status: "error", error: errorText(error) };
  }
}

export async function pickPlaylistJsonFile(): Promise<PickPlaylistJsonResult> {
  const bridge =
    typeof window !== "undefined" ? window.linerElectron : undefined;
  if (bridge?.playlistPickJson) {
    try {
      const result = await bridge.playlistPickJson();
      if (result.cancelled) return { status: "cancelled" };
      if (result.success && typeof result.content === "string") {
        return {
          status: "picked",
          name: result.name || "playlist.json",
          content: result.content,
        };
      }
      return { status: "error", error: result.error };
    } catch (error) {
      return { status: "error", error: errorText(error) };
    }
  }

  // Browser mode: pick the file with a hidden input.
  if (typeof document === "undefined") {
    return { status: "error", error: "File import is unavailable." };
  }
  return new Promise((resolve) => {
    const input = document.createElement("input");
    input.type = "file";
    input.accept = ".json,application/json";
    input.style.display = "none";
    let settled = false;
    const finish = (result: PickPlaylistJsonResult) => {
      if (settled) return;
      settled = true;
      input.remove();
      resolve(result);
    };
    input.addEventListener("cancel", () => finish({ status: "cancelled" }), {
      once: true,
    });
    input.addEventListener(
      "change",
      () => {
        const file = input.files?.[0];
        if (!file) {
          finish({ status: "cancelled" });
          return;
        }
        if (file.size > MAX_BROWSER_FILE_BYTES) {
          finish({ status: "error", error: "File is too large." });
          return;
        }
        void file
          .text()
          .then((content) =>
            finish({ status: "picked", name: file.name, content }),
          )
          .catch((error: unknown) =>
            finish({ status: "error", error: errorText(error) }),
          );
      },
      { once: true },
    );
    document.body.appendChild(input);
    input.click();
  });
}
