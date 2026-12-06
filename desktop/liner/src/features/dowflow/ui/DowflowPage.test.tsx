import React, { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import DowflowPage from "./DowflowPage";

(
  globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

const READY = {
  state: "ready" as const,
  origin: "http://127.0.0.1:8765/",
  owned: true,
  pid: 42,
  restarts: 0,
};

function renderPage() {
  return (
    <MemoryRouter initialEntries={["/dowflow"]}>
      <Routes>
        <Route path="/dowflow" element={<DowflowPage />} />
        <Route path="/" element={<div data-testid="liner-home" />} />
      </Routes>
    </MemoryRouter>
  );
}

describe("DowflowPage", () => {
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
    delete (window as any).linerElectron;
    container.remove();
    vi.restoreAllMocks();
  });

  it("embeds the existing DowFlow pages from the local server", async () => {
    (window as any).linerElectron = {
      localServerStatus: vi.fn().mockResolvedValue(READY),
      onLocalServerStatus: vi.fn(() => () => {}),
    };

    await act(async () => {
      root.render(renderPage());
    });
    await act(async () => {
      await Promise.resolve();
    });

    const frame = container.querySelector("iframe");
    expect(frame).not.toBeNull();
    expect(frame?.getAttribute("src")).toBe("http://127.0.0.1:8765/");
    expect(frame?.getAttribute("allow")).toContain("fullscreen");
  });

  it("uses the local server origin when the Electron bridge is unavailable", async () => {
    await act(async () => {
      root.render(renderPage());
    });

    const frame = container.querySelector("iframe");
    expect(frame?.getAttribute("src")).toBe("http://127.0.0.1:8765/");
  });

  it("offers a way back to Music when the embedded menu cannot start", async () => {
    (window as any).linerElectron = {
      localServerStatus: vi.fn().mockResolvedValue({
        state: "error",
        origin: "",
        owned: true,
        pid: 0,
        restarts: 0,
        message: "boom",
      }),
      onLocalServerStatus: vi.fn(() => () => {}),
      retryLocalServer: vi.fn().mockResolvedValue(READY),
    };

    await act(async () => {
      root.render(renderPage());
    });
    await act(async () => {
      await Promise.resolve();
    });

    const back = container.querySelector(
      '[data-testid="dowflow-back-to-music"]',
    );
    expect(back).not.toBeNull();

    await act(async () => {
      (back as HTMLButtonElement).click();
      await Promise.resolve();
    });

    expect(
      container.querySelector('[data-testid="liner-home"]'),
    ).not.toBeNull();
  });

  it("offers a retry after an error and then embeds the recovered server", async () => {
    const retryLocalServer = vi.fn().mockResolvedValue(READY);
    (window as any).linerElectron = {
      localServerStatus: vi.fn().mockResolvedValue({
        state: "error",
        origin: "",
        owned: true,
        pid: 0,
        restarts: 0,
        message: "boom",
      }),
      onLocalServerStatus: vi.fn(() => () => {}),
      retryLocalServer,
    };

    await act(async () => {
      root.render(renderPage());
    });
    await act(async () => {
      await Promise.resolve();
    });

    const button = container.querySelector("button");
    expect(button).not.toBeNull();

    await act(async () => {
      button?.click();
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(retryLocalServer).toHaveBeenCalledTimes(1);
    const frame = container.querySelector("iframe");
    expect(frame?.getAttribute("src")).toBe("http://127.0.0.1:8765/");
  });

  it("returns to Liner when the embedded Music card asks for it", async () => {
    (window as any).linerElectron = {
      localServerStatus: vi.fn().mockResolvedValue(READY),
      onLocalServerStatus: vi.fn(() => () => {}),
    };

    await act(async () => {
      root.render(renderPage());
    });
    await act(async () => {
      await Promise.resolve();
    });

    const frame = container.querySelector("iframe");
    expect(frame).not.toBeNull();

    await act(async () => {
      window.dispatchEvent(
        new MessageEvent("message", {
          origin: "http://127.0.0.1:8765",
          data: { type: "dowflow:open-liner" },
          source: frame?.contentWindow as MessageEventSource | null,
        }),
      );
      await Promise.resolve();
    });

    expect(
      container.querySelector('[data-testid="liner-home"]'),
    ).not.toBeNull();
  });
});
