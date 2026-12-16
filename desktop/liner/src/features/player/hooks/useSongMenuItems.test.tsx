// @vitest-environment jsdom
import React from "react";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { createRoot, Root } from "react-dom/client";
import { act } from "react";
import { useSongMenuItems, SongMenuContext } from "./useSongMenuItems";
import { showToast } from "@/shared/ui";
import type { DropdownMenuItem } from "@/shared/ui/DropdownMenu";

(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;

const { sharePlaylistByIdMock } = vi.hoisted(() => ({
  sharePlaylistByIdMock: vi.fn(),
}));

vi.mock("@/features/library/hooks/usePlaylistShare", () => ({
  sharePlaylistById: sharePlaylistByIdMock,
}));

vi.mock("@/features/library", () => ({
  usePlaylistsList: () => ({ data: { playlists: [] } }),
  useToggleTrackLike: () => vi.fn(),
  useIsTrackLiked: () => false,
  useModalStore: {
    getState: () => ({
      openAddToPlaylist: vi.fn(),
      openRemoveFromPlaylist: vi.fn(),
      openAddToLibrary: vi.fn(),
    }),
  },
}));

vi.mock("@/languages", () => ({
  useTranslation: () => ({
    t: (key: string) => {
      const dict: Record<string, string> = {
        "common.start_radio": "Start station",
        "common.play_next": "Play next",
        "common.add_to_queue": "Add to queue",
        "common.like": "Like",
        "common.unlike": "Unlike",
        "common.add_to_playlist": "Add to playlist",
        "common.remove_from_playlist": "Remove from playlist",
        "common.add_to_library": "Add to library",
        "common.share": "Share",
        "common.share_playlist": "Share playlist",
        "common.link_copied": "Link copied",
        "common.json_file_created": "JSON file created",
        "common.json_export_failed": "Could not create the JSON file",
      };
      return dict[key] || key;
    },
  }),
}));

vi.mock("@/shared/ui", () => ({
  showToast: vi.fn(),
}));

describe("useSongMenuItems", () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    vi.clearAllMocks();
    sharePlaylistByIdMock.mockReset();
    sharePlaylistByIdMock.mockResolvedValue({
      status: "saved",
      fileName: "Road trip.json",
    });
    Object.assign(navigator, {
      clipboard: {
        writeText: vi.fn().mockResolvedValue(undefined),
      },
    });
  });

  afterEach(() => {
    act(() => {
      root.unmount();
    });
    document.body.removeChild(container);
    vi.restoreAllMocks();
  });

  function renderHookHelper(ctx: SongMenuContext) {
    let result: DropdownMenuItem[] = [];
    function TestComponent() {
      result = useSongMenuItems(ctx);
      return null;
    }
    act(() => {
      root.render(<TestComponent />);
    });
    return () => result;
  }

  it("includes share item for a standard track and copies track link to clipboard", () => {
    const getResult = renderHookHelper({
      id: "track-123",
      title: "Tarde o temprano",
      artists: "Nsqk",
      coverUrl: "https://covers.tryliner.fun/test.jpg",
    });

    const items = getResult();
    const shareItem = items.find((item) => item.id === "share");
    expect(shareItem).toBeDefined();
    expect(shareItem?.label).toBe("Share");

    act(() => {
      shareItem?.onClick?.();
    });

    expect(navigator.clipboard.writeText).toHaveBeenCalledWith(
      "https://link.tryliner.fun/track?id=track-123",
    );
    expect(showToast).toHaveBeenCalledWith("Link copied", "checkmark", {
      description: "Tarde o temprano — Nsqk",
    });
  });

  it("includes share item when inside a playlist with remove-from-playlist option", async () => {
    const getResult = renderHookHelper({
      id: "track-456",
      title: "SANGRE !",
      artists: "Nsqk",
      coverUrl: "https://covers.tryliner.fun/test2.jpg",
      playlistId: "playlist-1",
      playlistItemId: "item-1",
      playlistTitle: "Road trip",
    });

    const items = getResult();
    const ids = items.map((i) => i.id);
    expect(ids).toContain("share");
    expect(ids).toContain("share-playlist");
    expect(ids).toContain("remove-from-playlist");

    const shareItem = items.find((item) => item.id === "share");
    act(() => {
      shareItem?.onClick?.();
    });

    expect(navigator.clipboard.writeText).toHaveBeenCalledWith(
      "https://link.tryliner.fun/track?id=track-456",
    );

    const sharePlaylistItem = items.find(
      (item) => item.id === "share-playlist",
    );
    expect(sharePlaylistItem?.label).toBe("Share playlist");
    await act(async () => {
      sharePlaylistItem?.onClick?.();
    });
    expect(sharePlaylistByIdMock).toHaveBeenCalledWith(
      "playlist-1",
      "Road trip",
    );
    expect(showToast).toHaveBeenCalledWith("JSON file created", "checkmark", {
      description: "Road trip.json",
    });
  });

  it("exports a playlist as a JSON file from the share item", async () => {
    const getResult = renderHookHelper({
      id: "local-playlist:pl-1",
      title: "Road trip",
      artists: "Me",
      coverUrl: "",
      searchType: "playlist",
    });

    const shareItem = getResult().find((item) => item.id === "share");
    await act(async () => {
      shareItem?.onClick?.();
    });

    expect(sharePlaylistByIdMock).toHaveBeenCalledWith(
      "local-playlist:pl-1",
      "Road trip",
    );
    expect(navigator.clipboard.writeText).not.toHaveBeenCalled();
    expect(showToast).toHaveBeenCalledWith("JSON file created", "checkmark", {
      description: "Road trip.json",
    });
  });

  it("includes share item for non-track entities (e.g. album)", () => {
    const getResult = renderHookHelper({
      id: "album-789",
      title: "ROY",
      artists: "Nsqk",
      coverUrl: "https://covers.tryliner.fun/album.jpg",
      searchType: "album",
    });

    const items = getResult();
    const ids = items.map((i) => i.id);
    expect(ids).toContain("add-to-library");
    expect(ids).toContain("share");

    const shareItem = items.find((item) => item.id === "share");
    act(() => {
      shareItem?.onClick?.();
    });

    expect(navigator.clipboard.writeText).toHaveBeenCalledWith(
      "https://link.tryliner.fun/album?id=album-789",
    );
  });

  it("adds a remove-from-queue entry only for queue rows", () => {
    const onRemoveFromQueue = vi.fn();
    const entry = renderHookHelper({
      id: "t1",
      title: "Demo",
      artists: "Me",
      coverUrl: "",
      onRemoveFromQueue,
    })().find((item) => item.id === "remove-from-queue");
    expect(entry?.label).toBe("common.remove_from_queue");
    expect(entry?.danger).toBe(true);
    act(() => entry?.onClick?.());
    expect(onRemoveFromQueue).toHaveBeenCalledTimes(1);

    const elsewhere = renderHookHelper({
      id: "t1",
      title: "Demo",
      artists: "Me",
      coverUrl: "",
    })();
    expect(elsewhere.map((item) => item.id)).not.toContain("remove-from-queue");
  });
});
