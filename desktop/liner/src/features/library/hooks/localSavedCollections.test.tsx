// @vitest-environment jsdom
import React, { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createRoot, type Root } from "react-dom/client";

(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;

vi.mock("@/shared/api", () => ({
  api: {
    saveCollection: vi.fn(async () => undefined),
    removeCollection: vi.fn(async () => undefined),
    listSavedCollections: vi.fn(async () => ({ items: [] })),
  },
  getAuthSession: () => null,
  toClientTrack: (track: any) => track,
  mediaUrl: (url: string) => url,
  toMaxQualityAvatarUrl: (url: string) => url,
}));

vi.mock("@/shared/api/clientCatalog", () => ({
  clientCatalog: { resolveSnapshot: vi.fn(async () => null) },
}));

const flush = () =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });

describe("saved collections without an account", () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    window.localStorage.clear();
    vi.clearAllMocks();
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
  });

  it("saves an artist on this device and removes it from the library", async () => {
    const { useSaveExternalItem, useRemoveExternalItem } =
      await import("./useLibraryMutations");
    const { useExternalItems } = await import("./useExternalItems");
    const { api } = await import("@/shared/api");

    let save!: ReturnType<typeof useSaveExternalItem>;
    let remove!: ReturnType<typeof useRemoveExternalItem>;
    let artists: ReturnType<typeof useExternalItems> | undefined;
    function Probe() {
      save = useSaveExternalItem();
      remove = useRemoveExternalItem();
      artists = useExternalItems("artist");
      return null;
    }

    await act(async () => {
      root.render(<Probe />);
    });
    await act(async () => {
      await save.mutateAsync({
        type: "artist",
        id: "artist-1",
        snapshot: {
          id: "artist-1",
          name: "Malcolm Todd",
          title: "Malcolm Todd",
        },
      });
    });
    await flush();

    expect(api.saveCollection).not.toHaveBeenCalled();
    expect(artists?.data.map((item) => item.title)).toContain("Malcolm Todd");

    await act(async () => {
      await remove.mutateAsync({ type: "artist", id: "artist-1" });
    });
    await flush();

    expect(api.removeCollection).not.toHaveBeenCalled();
    expect(artists?.data.map((item) => item.id)).not.toContain("artist-1");
  });
});
