// @vitest-environment jsdom
import React, { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createRoot, type Root } from "react-dom/client";

(
  globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

const mocks = vi.hoisted(() => ({
  pickPlaylistJsonFile: vi.fn(),
  toast: vi.fn(),
  notifyLibraryChanged: vi.fn(),
}));

vi.mock("framer-motion", () => {
  const cache: Record<string, any> = {};
  return {
    AnimatePresence: ({ children }: any) => <>{children}</>,
    motion: new Proxy(
      {},
      {
        get: (_target, prop: string) => {
          if (!cache[prop]) {
            cache[prop] = React.forwardRef(
              ({ children, className, style, ...props }: any, ref: any) => {
                const cleanProps = { ...props };
                delete cleanProps.layoutId;
                delete cleanProps.transition;
                delete cleanProps.initial;
                delete cleanProps.animate;
                delete cleanProps.exit;
                return React.createElement(
                  prop,
                  { ref, className, style, ...cleanProps },
                  children,
                );
              },
            );
          }
          return cache[prop];
        },
      },
    ),
  };
});

vi.mock("@/languages", () => ({
  useTranslation: () => ({
    t: (key: string, vars?: Record<string, string | number>) => {
      const dict: Record<string, string> = {
        "common.from_scratch": "From scratch",
        "common.import": "Import",
        "common.cancel": "Cancel",
        "common.importing": "Importing...",
        "common.import_json_file": "Import a JSON file",
        "common.import_playlist": "Import a playlist",
        "common.import_playlist_description": "From a link or JSON",
        "common.paste_link_placeholder": "Paste a link",
        "common.import_sources_hint": "Hint",
        "common.json_import_failed": "JSON import failed",
        "common.json_invalid_file": "Invalid JSON file",
        "common.json_unsupported_file": "Not a DowFlow playlist",
        "common.json_invalid_track": "Invalid track",
        "common.imported_playlist": "Imported playlist",
        "common.playlist_imported": "Imported {name} ({count})",
        "common.added_to_playlist": "Added to playlist",
        "common.name_required": "Name required",
        "common.playlist_name": "Name",
        "common.description_placeholder": "Description",
        "common.create": "Create",
        "common.failed_import_playlist": "Import failed",
      };
      const template = dict[key] ?? key;
      return Object.entries(vars ?? {}).reduce(
        (text, [name, value]) => text.replaceAll(`{${name}}`, String(value)),
        template,
      );
    },
  }),
}));

vi.mock("../../hooks", () => ({
  useCreatePlaylist: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useAddPlaylistTracks: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));

vi.mock("../../hooks/usePlaylists", () => ({
  notifyLibraryChanged: mocks.notifyLibraryChanged,
}));

vi.mock("../../store/importStore", () => ({
  useImportStore: { getState: () => ({ startImport: vi.fn() }) },
}));

vi.mock("@/shared/utils/playlistShare", () => ({
  pickPlaylistJsonFile: mocks.pickPlaylistJsonFile,
}));

vi.mock("@/shared/api", () => ({
  resolveApiErrorMessage: (_error: unknown, _t: unknown, key: string) => key,
}));

vi.mock("@/shared/youtube", () => ({
  isYoutubeHost: () => false,
}));

vi.mock("@/shared/ui/Dialog", () => ({
  default: ({ open, children }: any) => (open ? <div>{children}</div> : null),
}));

vi.mock("@/shared/ui/Tooltip", () => ({
  default: ({ children }: any) => <>{children}</>,
}));

vi.mock("@/shared/ui", () => ({
  useToast: () => ({ toast: mocks.toast }),
  DialogActions: ({ children }: any) => <div>{children}</div>,
  DialogButton: ({ children, loading: _loading, disabled, ...props }: any) => (
    <button {...props} disabled={disabled}>
      {children}
    </button>
  ),
  DialogHeader: ({ title, description }: any) => (
    <header>
      <h2>{title}</h2>
      <p>{description}</p>
    </header>
  ),
}));

import CreatePlaylistModal from "./CreatePlaylistModal";
import { useModalStore } from "../../store/modalStore";
import { deleteLocalPlaylist, getLocalPlaylists } from "../../local/playlists";
import { serializePlaylistFile } from "@/shared/utils/playlistFile";

const flush = () =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });

function clickButton(root: HTMLElement, label: string) {
  const button = [...root.querySelectorAll("button")].find(
    (item) => item.textContent?.trim() === label,
  );
  if (!button) throw new Error(`Button not found: ${label}`);
  act(() => {
    button.click();
  });
}

describe("CreatePlaylistModal JSON import", () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    window.localStorage.clear();
    for (const playlist of getLocalPlaylists()) {
      deleteLocalPlaylist(playlist.id);
    }
    vi.clearAllMocks();
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    useModalStore.setState({
      createPlaylistOpen: true,
      createPlaylistInitialUrl: "",
      createPlaylistPendingTrack: null,
    });
    if (!globalThis.requestAnimationFrame) {
      globalThis.requestAnimationFrame = ((callback: FrameRequestCallback) =>
        setTimeout(
          () => callback(0),
          0,
        ) as unknown as number) as typeof requestAnimationFrame;
      globalThis.cancelAnimationFrame = ((handle: number) =>
        clearTimeout(handle)) as typeof cancelAnimationFrame;
    }
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    useModalStore.setState({
      createPlaylistOpen: false,
      createPlaylistInitialUrl: "",
      createPlaylistPendingTrack: null,
    });
  });

  it("imports a picked JSON playlist locally and closes the modal", async () => {
    const content = serializePlaylistFile({
      title: "Partagée",
      description: "Depuis un fichier",
      tracks: [
        {
          id: "dQw4w9WgXcQ",
          title: "Never Gonna Give You Up",
          artists: "Rick Astley",
          coverUrl: "https://img/cover.jpg",
          durationMs: 213_000,
          playCount: 0,
        },
      ],
    });
    mocks.pickPlaylistJsonFile.mockResolvedValue({
      status: "picked",
      name: "Partagée.json",
      content,
    });

    act(() => {
      root.render(<CreatePlaylistModal />);
    });
    // The tab buttons share their labels with dialog buttons, so pick the
    // actual "Import" tab by its pressed state.
    const importTab = [...container.querySelectorAll("button")].find(
      (button) =>
        button.getAttribute("aria-pressed") !== null &&
        button.textContent?.trim() === "Import",
    );
    if (!importTab) throw new Error("Import tab not found");
    act(() => {
      importTab.click();
    });

    const libraryChanged = vi.fn();
    window.addEventListener("library:changed", libraryChanged);
    clickButton(container, "Import a JSON file");
    await flush();
    window.removeEventListener("library:changed", libraryChanged);

    const playlists = getLocalPlaylists();
    expect(playlists).toHaveLength(1);
    expect(playlists[0]).toMatchObject({
      title: "Partagée",
      description: "Depuis un fichier",
    });
    expect(playlists[0].id.startsWith("local-playlist:")).toBe(true);
    expect(playlists[0].tracks[0]).toMatchObject({
      id: "dQw4w9WgXcQ",
      title: "Never Gonna Give You Up",
      artists: "Rick Astley",
      coverUrl: "https://img/cover.jpg",
      durationMs: 213_000,
    });
    expect(useModalStore.getState().createPlaylistOpen).toBe(false);
    expect(mocks.toast).toHaveBeenCalledWith(
      "Imported Partagée (1)",
      "checkmark",
    );
    expect(libraryChanged).toHaveBeenCalled();
  });

  it("shows an error and keeps the modal open for an invalid JSON file", async () => {
    mocks.pickPlaylistJsonFile.mockResolvedValue({
      status: "picked",
      name: "bad.json",
      content: "{broken",
    });

    act(() => {
      root.render(<CreatePlaylistModal />);
    });
    const importTab = [...container.querySelectorAll("button")].find(
      (button) =>
        button.getAttribute("aria-pressed") !== null &&
        button.textContent?.trim() === "Import",
    )!;
    act(() => {
      importTab.click();
    });
    clickButton(container, "Import a JSON file");
    await flush();

    expect(container.textContent).toContain("Invalid JSON file");
    expect(getLocalPlaylists()).toHaveLength(0);
    expect(useModalStore.getState().createPlaylistOpen).toBe(true);
  });
});
