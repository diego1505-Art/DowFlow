import { useCallback } from "react";
import { fetchCollectionData } from "@/features/collection/hooks/useCollection";
import { useTranslation } from "@/languages";
import { useToast, type ToastCallable } from "@/shared/ui";
import {
  savePlaylistJsonFile,
  type SavePlaylistJsonResult,
} from "@/shared/utils/playlistShare";
import type { PlaylistFileInput } from "@/shared/utils/playlistFile";
import { getLocalPlaylist, isLocalPlaylistId } from "../local/playlists";

export async function sharePlaylistById(
  id: string,
  fallbackTitle?: string,
): Promise<SavePlaylistJsonResult> {
  try {
    const local = getLocalPlaylist(id);
    if (local) {
      return await savePlaylistJsonFile({
        title: local.title || fallbackTitle || "Playlist",
        description: local.description,
        tracks: local.tracks,
      });
    }
    if (isLocalPlaylistId(id)) {
      return { status: "error", error: "Playlist not found." };
    }
    const data = await fetchCollectionData("playlist", id);
    return await savePlaylistJsonFile({
      title: data.title || fallbackTitle || "Playlist",
      description: data.description,
      tracks: data.tracks,
    });
  } catch (error) {
    return {
      status: "error",
      error: error instanceof Error ? error.message : String(error),
    };
  }
}

export function notifyPlaylistShareResult(
  result: SavePlaylistJsonResult,
  t: (key: string) => string,
  toast: ToastCallable,
): void {
  if (result.status === "saved") {
    toast(t("common.json_file_created"), "checkmark", {
      description: result.fileName,
    });
  } else if (result.status === "error") {
    toast(t("common.json_export_failed"), "error", {
      description: result.error,
    });
  }
}

export function usePlaylistShare() {
  const { t } = useTranslation();
  const { toast } = useToast();
  return useCallback(
    async (input: PlaylistFileInput) => {
      const result = await savePlaylistJsonFile(input);
      notifyPlaylistShareResult(result, t, toast);
    },
    [toast, t],
  );
}
