import { useEffect } from "react";
import {
  api,
  getAuthSession,
  mediaUrl,
  toMaxQualityAvatarUrl,
} from "@/shared/api";
import {
  freshFor,
  revalidateResource,
  useCachedResource,
} from "@/shared/cache/useCachedResource";
import { useSessionOwner } from "@/features/home/hooks/sessionAwareLoad";
import { getLocalSavedCollections } from "../local/savedCollections";
import type { LibraryItemViewModel } from "../types";

export type EntityType = "album" | "artist" | "playlist";

const EMPTY_ITEMS: LibraryItemViewModel[] = [];
const SAVED_ITEMS_POLICY = { isFresh: freshFor(5 * 60_000) };

function toLibraryItem(
  type: EntityType,
  entry: Record<string, any>,
): LibraryItemViewModel {
  const value = entry[type];
  const rawCover = value.cover ? mediaUrl(value.cover.url) : "";
  const cover = type === "artist" ? toMaxQualityAvatarUrl(rawCover) : rawCover;
  return {
    id: value.id,
    title: type === "artist" ? value.name : value.title,
    subtitle:
      type === "artist"
        ? "Artist"
        : type === "playlist"
          ? value.author ||
            (value.trackCount ? `${value.trackCount} tracks` : "Playlist")
          : [
              value.year,
              value.trackCount ? `${value.trackCount} tracks` : undefined,
            ]
              .filter(Boolean)
              .join(" • "),
    imageUrl: cover,
    kind: type,
    href:
      type === "artist"
        ? `/artist?id=${encodeURIComponent(value.id)}`
        : type === "playlist"
          ? `/collection?type=playlist&id=${encodeURIComponent(value.id)}`
          : `/collection?type=album&id=${encodeURIComponent(value.id)}`,
    addedAt: entry.savedAt,
    trackCount: value.trackCount,
    isOwned: false,
  };
}

async function loadSavedItems(
  type: EntityType,
): Promise<LibraryItemViewModel[]> {
  if (!getAuthSession()?.accessToken) {
    // DowFlow has no account: saved albums, artists and playlists stay on
    // this device instead of failing with a 401.
    return getLocalSavedCollections(type).map((entry) =>
      toLibraryItem(type, {
        savedAt: entry.savedAt,
        [type]: { ...entry.snapshot, id: entry.id },
      }),
    );
  }
  const collectionType =
    type === "album" ? "albums" : type === "artist" ? "artists" : "playlists";
  const response = await api.listSavedCollections(collectionType);
  return response.items.map((entry) =>
    toLibraryItem(type, entry as Record<string, any>),
  );
}

export function useExternalItems(type: EntityType) {
  const owner = useSessionOwner();
  const key = `library:saved:${type}:${owner}`;
  const { data, isLoading } = useCachedResource(
    key,
    () => loadSavedItems(type),
    SAVED_ITEMS_POLICY,
  );

  useEffect(() => {
    const refresh = () =>
      void revalidateResource(key, () => loadSavedItems(type), { force: true });
    window.addEventListener("library:changed", refresh);
    return () => window.removeEventListener("library:changed", refresh);
  }, [key, type]);

  return { data: data ?? EMPTY_ITEMS, isLoading };
}
