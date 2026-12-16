import React, { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createRoot, type Root } from "react-dom/client";
import { QuitMusicButton } from "./QuitMusicButton";

(
  globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

describe("QuitMusicButton", () => {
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

  it("closes the Music window from the DowFlow logo mark", async () => {
    const close = vi.fn().mockResolvedValue(undefined);
    (window as { linerElectron?: unknown }).linerElectron = { close };

    await act(async () => {
      root.render(<QuitMusicButton />);
    });

    const button = container.querySelector('[data-testid="quit-music"]');
    expect(button).not.toBeNull();
    expect(button?.getAttribute("aria-label")).toBeTruthy();
    expect(button?.querySelector("img")?.getAttribute("alt")).toBe(
      "DowFlow Music",
    );
    expect(button?.textContent?.trim()).toBe("");
    expect(container.querySelector("a")).toBeNull();

    await act(async () => {
      (button as HTMLButtonElement).click();
      await Promise.resolve();
    });

    expect(close).toHaveBeenCalledTimes(1);
  });

  it("closes the browser window when the desktop bridge is absent", async () => {
    const close = vi.spyOn(window, "close").mockImplementation(() => {});

    await act(async () => {
      root.render(<QuitMusicButton />);
    });

    await act(async () => {
      (
        container.querySelector(
          '[data-testid="quit-music"]',
        ) as HTMLButtonElement
      ).click();
    });

    expect(close).toHaveBeenCalledTimes(1);
  });
});
