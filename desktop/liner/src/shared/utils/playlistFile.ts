import type { Track, TrackArtist } from "@/shared/types";

export const PLAYLIST_FILE_FORMAT = "dowflow-playlist";
export const PLAYLIST_FILE_VERSION = 1;

export type PlaylistFileErrorCode =
  "invalid_json" | "unsupported_format" | "invalid_track";

export class PlaylistFileError extends Error {
  readonly code: PlaylistFileErrorCode;

  constructor(code: PlaylistFileErrorCode, message: string) {
    super(message);
    this.name = "PlaylistFileError";
    this.code = code;
  }
}

export interface PlaylistShareFileTrack {
  id: string;
  title: string;
  artists: string;
  artistId?: string;
  artistList?: TrackArtist[];
  coverUrl: string;
  durationMs: number;
  album?: { id?: string; title: string };
  explicit?: boolean;
  audioVariant?: Track["audioVariant"];
  releaseDate?: string;
}

export interface PlaylistShareFile {
  format: typeof PLAYLIST_FILE_FORMAT;
  version: typeof PLAYLIST_FILE_VERSION;
  title: string;
  description?: string;
  exportedAt: string;
  tracks: PlaylistShareFileTrack[];
}

export interface PlaylistFileInput {
  title: string;
  description?: string;
  tracks: readonly Track[];
}

export interface ParsedPlaylistFile {
  title: string;
  description?: string;
  tracks: Track[];
}

const MAX_TITLE_LENGTH = 200;
const MAX_DESCRIPTION_LENGTH = 2000;
const MAX_TRACK_ID_LENGTH = 256;
const MAX_TRACK_TITLE_LENGTH = 500;
const MAX_ARTIST_NAME_LENGTH = 300;
const MAX_ARTISTS_TEXT_LENGTH = 1000;
const MAX_ARTIST_LIST_LENGTH = 50;
const MAX_COVER_URL_LENGTH = 4000;
const MAX_TRACKS = 5000;
const MAX_PLAYLIST_FILE_CHARS = 10 * 1024 * 1024;

function cleanText(value: unknown, maxLength: number): string {
  return typeof value === "string" ? value.trim().slice(0, maxLength) : "";
}

function cleanArtists(value: unknown): TrackArtist[] {
  if (!Array.isArray(value)) return [];
  return value.slice(0, MAX_ARTIST_LIST_LENGTH).flatMap((entry) => {
    if (typeof entry === "string") {
      const name = entry.trim().slice(0, MAX_ARTIST_NAME_LENGTH);
      return name ? [{ name }] : [];
    }
    if (!entry || typeof entry !== "object") return [];
    const raw = entry as Record<string, unknown>;
    const name = cleanText(raw.name, MAX_ARTIST_NAME_LENGTH);
    if (!name) return [];
    const id = cleanText(raw.id, MAX_TRACK_ID_LENGTH);
    return [{ ...(id ? { id } : {}), name }];
  });
}

function normalizeDuration(value: unknown): number {
  const duration = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(duration) || duration <= 0) return 0;
  return Math.round(duration);
}

function serializeTrack(track: Track): PlaylistShareFileTrack {
  const artistList = cleanArtists(track.artistList);
  const artists =
    track.artists?.trim() || artistList.map((artist) => artist.name).join(", ");
  const albumTitle = track.album?.title?.trim();
  const albumId = track.album?.id?.trim();
  return {
    id: track.id,
    title: track.title,
    artists,
    ...(track.artistId ? { artistId: track.artistId } : {}),
    ...(artistList.length > 0 ? { artistList } : {}),
    coverUrl: track.coverUrl ?? "",
    durationMs: normalizeDuration(track.durationMs),
    ...(albumTitle
      ? { album: { ...(albumId ? { id: albumId } : {}), title: albumTitle } }
      : {}),
    ...(track.explicit ? { explicit: true } : {}),
    ...(track.audioVariant ? { audioVariant: track.audioVariant } : {}),
    ...(track.releaseDate ? { releaseDate: track.releaseDate } : {}),
  };
}

export function buildPlaylistFile(
  playlist: PlaylistFileInput,
): PlaylistShareFile {
  const title = playlist.title.trim().slice(0, MAX_TITLE_LENGTH) || "Playlist";
  const description = playlist.description
    ?.trim()
    .slice(0, MAX_DESCRIPTION_LENGTH);
  return {
    format: PLAYLIST_FILE_FORMAT,
    version: PLAYLIST_FILE_VERSION,
    title,
    ...(description ? { description } : {}),
    exportedAt: new Date().toISOString(),
    tracks: playlist.tracks.map(serializeTrack),
  };
}

export function serializePlaylistFile(playlist: PlaylistFileInput): string {
  return `${JSON.stringify(buildPlaylistFile(playlist), null, 2)}\n`;
}

function parseTrack(value: unknown, index: number): Track {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new PlaylistFileError(
      "invalid_track",
      `Track ${index + 1} is not an object.`,
    );
  }
  const raw = value as Record<string, unknown>;
  const id = cleanText(raw.id, MAX_TRACK_ID_LENGTH);
  const title = cleanText(raw.title, MAX_TRACK_TITLE_LENGTH);
  if (!id || !title) {
    throw new PlaylistFileError(
      "invalid_track",
      `Track ${index + 1} needs an id and a title.`,
    );
  }

  let artistList = cleanArtists(raw.artistList);
  if (artistList.length === 0) {
    artistList = cleanArtists(raw.artists);
  }
  if (artistList.length === 0 && raw.artist !== undefined) {
    const singleArtist = cleanArtists([raw.artist]);
    if (singleArtist.length > 0) artistList = singleArtist;
  }

  let artists = cleanText(raw.artists, MAX_ARTISTS_TEXT_LENGTH);
  if (!artists) artists = cleanText(raw.artist, MAX_ARTISTS_TEXT_LENGTH);
  if (!artists) {
    artists = artistList.map((artist) => artist.name).join(", ");
  }
  if (artistList.length === 0 && artists) {
    artistList = artists
      .split(",")
      .map((name) => name.trim())
      .filter(Boolean)
      .map((name) => ({ name }));
  }

  const rawAlbum = raw.album;
  let album: Track["album"];
  if (typeof rawAlbum === "string" && rawAlbum.trim()) {
    album = { id: "", title: rawAlbum.trim().slice(MAX_TRACK_TITLE_LENGTH) };
  } else if (rawAlbum && typeof rawAlbum === "object") {
    const albumRecord = rawAlbum as Record<string, unknown>;
    const albumTitle = cleanText(albumRecord.title, MAX_TRACK_TITLE_LENGTH);
    if (albumTitle) {
      const albumId = cleanText(albumRecord.id, MAX_TRACK_ID_LENGTH);
      album = { id: albumId, title: albumTitle };
    }
  }

  const rawCover = raw.cover;
  const coverUrl =
    cleanText(raw.coverUrl, MAX_COVER_URL_LENGTH) ||
    (typeof rawCover === "string"
      ? rawCover.trim().slice(0, MAX_COVER_URL_LENGTH)
      : "") ||
    (rawCover && typeof rawCover === "object"
      ? cleanText(
          (rawCover as Record<string, unknown>).url,
          MAX_COVER_URL_LENGTH,
        )
      : "");

  const artistId =
    cleanText(raw.artistId, MAX_TRACK_ID_LENGTH) ||
    artistList.find((artist) => artist.id)?.id;

  const audioVariant =
    raw.audioVariant === "music-video" || raw.audioVariant === "premium-only"
      ? raw.audioVariant
      : undefined;

  return {
    id,
    title,
    artists,
    ...(artistId ? { artistId } : {}),
    ...(artistList.length > 0 ? { artistList } : {}),
    coverUrl,
    durationMs: normalizeDuration(raw.durationMs),
    playCount: 0,
    ...(album ? { album } : {}),
    ...(raw.explicit === true ? { explicit: true } : {}),
    ...(audioVariant ? { audioVariant } : {}),
    ...(typeof raw.releaseDate === "string" && raw.releaseDate.trim()
      ? { releaseDate: raw.releaseDate.trim().slice(0, 100) }
      : {}),
  };
}

export function parsePlaylistFile(
  content: string,
  fallbackTitle = "Playlist",
): ParsedPlaylistFile {
  if (content.length > MAX_PLAYLIST_FILE_CHARS) {
    throw new PlaylistFileError(
      "unsupported_format",
      "This playlist file is too large.",
    );
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(content.replace(/^\uFEFF/, ""));
  } catch {
    throw new PlaylistFileError("invalid_json", "This file is not valid JSON.");
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new PlaylistFileError(
      "unsupported_format",
      "This file is not a DowFlow playlist.",
    );
  }
  const raw = parsed as Record<string, unknown>;
  if (
    raw.format !== PLAYLIST_FILE_FORMAT ||
    raw.version !== PLAYLIST_FILE_VERSION ||
    !Array.isArray(raw.tracks)
  ) {
    throw new PlaylistFileError(
      "unsupported_format",
      "This file is not a DowFlow playlist.",
    );
  }
  if (raw.tracks.length > MAX_TRACKS) {
    throw new PlaylistFileError(
      "unsupported_format",
      "This playlist has too many tracks.",
    );
  }

  const title =
    cleanText(raw.title, MAX_TITLE_LENGTH) ||
    fallbackTitle.trim().slice(0, MAX_TITLE_LENGTH) ||
    "Playlist";
  const description = cleanText(raw.description, MAX_DESCRIPTION_LENGTH);
  const tracks = raw.tracks.map((track, index) => parseTrack(track, index));
  return {
    title,
    ...(description ? { description } : {}),
    tracks,
  };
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

export function playlistJsonFileName(title: string): string {
  let base = replaceForbiddenFileNameChars(title)
    .replace(/\s+/g, " ")
    .replace(/^[.\s]+|[.\s]+$/g, "")
    .slice(0, 80)
    .trim();
  if (!base) base = "playlist";
  if (/^(con|prn|aux|nul|com[1-9]|lpt[1-9])$/i.test(base)) {
    base = `${base}-playlist`;
  }
  return `${base}.json`;
}
