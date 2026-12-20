// @vitest-environment jsdom
import React, { act } from "react";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { createRoot, type Root } from "react-dom/client";
import { useExternalItems } from "./useExternalItems";
import { api } from "@/shared/api";

(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;

const session = vi.hoisted(() => ({
  current: null as null | { accessToken: string; user: { id: string } },
}));

vi.mock("@/shared/api", () => ({
  api: { listSavedCollections: vi.fn() },
  mediaUrl: (url: string) => url,
  toMaxQualityAvatarUrl: (url: string) => url,
  getAuthSession: () => session.current,
}));

const artistsResponse = {
  items: [
    {
      savedAt: "2026-10-20T10:00:00.000Z",
      artist: { id: "a1", name: "SZA", cover: { url: "sza.jpg" } },
    },
  ],
};

let latest: ReturnType<typeof useExternalItems> | null = null;

function Probe() {
  latest = useExternalItems("artist");
  return null;
}

describe("useExternalItems", () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    vi.clearAllMocks();
    session.current = { accessToken: "token", user: { id: "u1" } };
    window.localStorage.clear();
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    vi.mocked(api.listSavedCollections).mockResolvedValue(
      artistsResponse as any,
    );
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    latest = null;
  });

  it("reports loading until saved artists arrive, then serves them instantly on the next open", async () => {
    await act(async () => {
      root.render(<Probe />);
    });
    expect(latest?.isLoading).toBe(false);
    expect(latest?.data.map((item) => item.title)).toEqual(["SZA"]);

    act(() => root.unmount());
    root = createRoot(container);
    vi.mocked(api.listSavedCollections).mockReturnValue(
      new Promise(() => undefined),
    );

    act(() => {
      root.render(<Probe />);
    });
    expect(latest?.isLoading).toBe(false);
    expect(latest?.data.map((item) => item.title)).toEqual(["SZA"]);
  });

  it("shows an artist saved on this device when no account exists", async () => {
    session.current = null;
    const { saveLocalCollection } = await import("../local/savedCollections");
    saveLocalCollection("artist", "local-1", {
      name: "Malcolm Todd",
      title: "Malcolm Todd",
      cover: { url: "malcolm.jpg" },
    });

    await act(async () => {
      root.render(<Probe />);
    });
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    expect(api.listSavedCollections).not.toHaveBeenCalled();
    expect(latest?.data.map((item) => item.title)).toEqual(["Malcolm Todd"]);
    expect(latest?.data[0]?.imageUrl).toBe("malcolm.jpg");
  });
});
