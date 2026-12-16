import React, { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import AppFrame from "./AppFrame";

const playerSnapshot = vi.hoisted(() => ({
  currentTrack: { id: "playing-track" } as { id: string } | null,
  status: "playing" as "idle" | "playing",
}));
const shortcutHandlers = vi.hoisted(() => ({
  openRightPanel: null as (() => void) | null,
}));

const modalState = {
  searchOpen: false,
  openSearch: () => {},
  closeSearch: () => {},
  toggleSearch: () => {},
  openSettings: () => {},
};

vi.mock("@/features/library", () => ({
  AddToPlaylistModal: () => null,
  AddToLibraryModal: () => null,
  RemoveFromPlaylistModal: () => null,
  RemoveFromLibraryModal: () => null,
  ImportLikesModal: () => null,
  CreatePlaylistModal: () => null,
  ImportReviewModal: () => null,
  LocalDropZone: () => null,
  useModalStore: (selector: (state: typeof modalState) => unknown) =>
    selector(modalState),
  usePlaylistsList: () => ({ data: { playlists: [] } }),
}));

vi.mock("@/features/settings", () => ({
  SettingsModal: () => null,
  useHasPageBackdrop: () => false,
  useEffectiveCoverGlow: () => false,
}));

vi.mock("@/features/updater", () => ({
  UpdateModal: () => null,
  UpdateToastBridge: () => null,
}));

vi.mock("@/features/youtube-auth", () => ({
  YoutubeSignInNotice: () => null,
}));

vi.mock("@/features/human-check", () => ({
  HumanCheckNotice: () => null,
}));

vi.mock("@/features/connectivity", () => ({
  useOfflineModeStore: (selector: (state: { offline: boolean }) => unknown) =>
    selector({ offline: false }),
}));

vi.mock("@/features/search/hooks", () => ({
  useSearchAll: () => ({
    items: [],
    loading: false,
    hasLoaded: false,
    runNow: () => {},
    partialWarning: null,
  }),
  useSearchTracks: () => ({
    tracks: [],
    loading: false,
    hasLoaded: false,
    runNow: () => {},
  }),
  useSearchArtists: () => ({
    artists: [],
    loading: false,
    hasLoaded: false,
    runNow: () => {},
  }),
  useSearchAlbums: () => ({
    albums: [],
    loading: false,
    hasLoaded: false,
    runNow: () => {},
  }),
  useSearchPlaylists: () => ({
    playlists: [],
    loading: false,
    hasLoaded: false,
    runNow: () => {},
  }),
}));

vi.mock("@/features/search", () => ({
  SearchHistoryList: () => null,
  useSearchHistoryStore: (
    selector: (state: { addItem: () => void; items: [] }) => unknown,
  ) => selector({ addItem: () => {}, items: [] }),
}));

vi.mock("@/features/search/ui/SearchResultsList", () => ({
  default: () => null,
}));

vi.mock("@/features/player", () => ({
  FullscreenPlayer: () => null,
  MiniPlayer: () => <div data-testid="mini-player" />,
  playerEngine: {
    subscribe: () => () => {},
    getSnapshot: () => playerSnapshot,
  },
  usePlayerState: () => ({
    status: "playing",
    queue: [],
    currentIndex: -1,
    currentTrack: playerSnapshot.currentTrack,
    positionMs: 0,
    durationMs: 0,
    volume: 1,
    repeat: "off",
    shuffle: false,
    error: null,
    playbackContext: null,
    playbackContextCover: null,
    playbackRate: 1,
    pitchSemitones: 0,
    isEqEnabled: false,
    eqGains: [],
  }),
  usePlayerStore: (
    selector: (state: {
      fullscreen: boolean;
      setFullscreen: () => void;
    }) => unknown,
  ) => selector({ fullscreen: false, setFullscreen: () => {} }),
  useGlassBlur: () => false,
}));

vi.mock("@/features/navigation/hooks/useWindowState", () => ({
  useWindowState: () => ({
    isEdgeToEdge: false,
    isFullScreen: false,
    isMaximized: false,
  }),
}));

vi.mock("@/features/navigation/hooks/useWindowPresence", () => ({
  useWindowPresence: () => {},
}));

vi.mock("@/features/navigation/hooks/useGlobalShortcuts", () => ({
  useGlobalShortcuts: (options: { openRightPanel?: () => void }) => {
    shortcutHandlers.openRightPanel = options.openRightPanel ?? null;
  },
}));

vi.mock("@/features/navigation/hooks/useDisableButtonFocus", () => ({
  useDisableButtonFocus: () => {},
}));

vi.mock("@/languages", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

vi.mock("next-themes", () => ({
  useTheme: () => ({ resolvedTheme: "dark" }),
}));

(
  globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

vi.stubGlobal(
  "ResizeObserver",
  class ResizeObserverStub {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
);

describe("AppFrame Music shell", () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    await act(async () => {
      root.unmount();
    });
    container.remove();
    vi.restoreAllMocks();
  });

  it("keeps the Music sidebar, player and history around a page", async () => {
    await act(async () => {
      root.render(
        <MemoryRouter initialEntries={["/library"]}>
          <AppFrame>
            <div data-testid="music-content" />
          </AppFrame>
        </MemoryRouter>,
      );
    });

    await act(async () => {
      shortcutHandlers.openRightPanel?.();
    });

    expect(
      container.querySelector('[data-testid="music-content"]'),
    ).not.toBeNull();
    expect(
      container.querySelector('[data-testid="liner-header"]'),
    ).not.toBeNull();
    const sidebar = container.querySelector('[data-testid="liner-sidebar"]');
    const header = container.querySelector('[data-testid="liner-header"]');
    expect(sidebar).not.toBeNull();
    expect(
      sidebar?.querySelector('[data-testid="quit-music"] img'),
    ).not.toBeNull();
    expect(header?.querySelector('[data-testid="quit-music"]')).toBeNull();
    expect(
      container.querySelector('[data-testid="liner-mini-player"]'),
    ).not.toBeNull();
    expect(
      container.querySelector('[data-testid="liner-queue-drawer"]'),
    ).not.toBeNull();
    expect(
      container.querySelector('[data-testid="history-nav-island"]'),
    ).not.toBeNull();
  });
});
