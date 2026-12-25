export interface LocalTrackRecord {
  id: string;
  title: string;
  artist: string;
  album?: string;
  durationMs: number;
  fileName: string;
  audioFile: string;
  mimeType: string;
  coverFile?: string;
  byteSize: number;
  addedAt: number;
  /** Which version of the file in the download folder this track came from. */
  sourceStamp?: string;
  /** Folder synced by DowFlow when this track was imported automatically. */
  sourceFolder?: string;
}

export interface LocalLibraryUsage {
  count: number;
  bytes: number;
}

export interface LocalImportResult {
  added: LocalTrackRecord[];
  duplicates: number;
  failed: string[];
  /** Tracks already in the library that received their sidecar cover now. */
  coversAdded: number;
  /** Auto-synced tracks removed because they came from another folder. */
  removed: number;
}

export const LOCAL_AUDIO_EXTENSIONS = [
  "mp3",
  "flac",
  "m4a",
  "aac",
  "ogg",
  "opus",
  "wav",
  "webm",
  // DowFlow's downloader saves single videos (Shorts included) as mp4/m4v;
  // they are reported as tracks and played for their audio.
  "mp4",
  "m4v",
] as const;
