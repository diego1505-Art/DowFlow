export type SavedCollectionType = "album" | "artist" | "playlist";

export interface LocalSavedCollection {
  type: SavedCollectionType;
  id: string;
  savedAt: string;
  snapshot: Record<string, unknown>;
}

const STORAGE_KEY = "liner_local_saved_collections_v1";

function isType(value: unknown): value is SavedCollectionType {
  return value === "album" || value === "artist" || value === "playlist";
}

function isEntry(value: unknown): value is LocalSavedCollection {
  if (!value || typeof value !== "object") return false;
  const entry = value as Partial<LocalSavedCollection>;
  return (
    isType(entry.type) &&
    typeof entry.id === "string" &&
    entry.id.length > 0 &&
    typeof entry.savedAt === "string" &&
    Boolean(entry.snapshot) &&
    typeof entry.snapshot === "object"
  );
}

function read(): LocalSavedCollection[] {
  if (typeof window === "undefined") return [];
  try {
    const parsed: unknown = JSON.parse(
      window.localStorage.getItem(STORAGE_KEY) ?? "[]",
    );
    return Array.isArray(parsed) ? parsed.filter(isEntry) : [];
  } catch {
    return [];
  }
}

let entries: LocalSavedCollection[] = read();

function write(next: LocalSavedCollection[]): boolean {
  if (typeof window !== "undefined") {
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
    } catch {
      // Keep the previous state when storage is full or unavailable so the
      // interface does not claim an item was saved when it was not.
      return false;
    }
  }
  entries = next;
  if (typeof window !== "undefined") {
    window.dispatchEvent(new Event("library:changed"));
  }
  return true;
}

/** Saved albums, artists or playlists of one type, newest first. */
export function getLocalSavedCollections(
  type: SavedCollectionType,
): LocalSavedCollection[] {
  return entries.filter((entry) => entry.type === type);
}

export function saveLocalCollection(
  type: SavedCollectionType,
  id: string,
  snapshot?: Record<string, unknown>,
): LocalSavedCollection {
  if (!id) throw new Error("This item cannot be saved to the library.");
  const entry: LocalSavedCollection = {
    type,
    id,
    savedAt: new Date().toISOString(),
    snapshot: { ...snapshot, id },
  };
  const next = [
    entry,
    ...entries.filter((item) => !(item.type === type && item.id === id)),
  ];
  if (!write(next)) {
    throw new Error("Could not save to the library on this device.");
  }
  return entry;
}

export function removeLocalCollection(
  type: SavedCollectionType,
  id: string,
): void {
  if (!entries.some((entry) => entry.type === type && entry.id === id)) return;
  write(entries.filter((entry) => !(entry.type === type && entry.id === id)));
}
