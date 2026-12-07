import React, { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter, useLocation } from "react-router-dom";
import type { DeeplinkTarget } from "../../electron/deeplink";
import DeeplinkHandler from "./DeeplinkHandler";

// The handler only needs these two entry points for a home deeplink. Mocking
// the player avoids loading its canvas/lottie runtime in jsdom.
vi.mock("@/shared/api", () => ({
  api: {},
  toClientTrack: vi.fn(),
}));
vi.mock("@/features/player", () => ({
  playerEngine: {},
}));

(
  globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

function LocationProbe() {
  const { pathname } = useLocation();
  return <span data-testid="location">{pathname}</span>;
}

describe("DeeplinkHandler", () => {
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
    delete (window as { linerElectron?: unknown }).linerElectron;
    container.remove();
    vi.restoreAllMocks();
  });

  it("brings an already running window back to Music from a home deeplink", async () => {
    const listeners: Array<(target: DeeplinkTarget) => void> = [];
    (window as { linerElectron?: unknown }).linerElectron = {
      onDeeplink: (callback: (target: DeeplinkTarget) => void) => {
        listeners.push(callback);
        return () => {};
      },
    };

    await act(async () => {
      root.render(
        <MemoryRouter initialEntries={["/library"]}>
          <DeeplinkHandler />
          <LocationProbe />
        </MemoryRouter>,
      );
    });

    expect(listeners).toHaveLength(1);
    expect(
      container.querySelector('[data-testid="location"]')?.textContent,
    ).toBe("/library");

    await act(async () => {
      listeners[0]?.({ type: "home" });
      await Promise.resolve();
    });

    expect(
      container.querySelector('[data-testid="location"]')?.textContent,
    ).toBe("/");
  });
});
