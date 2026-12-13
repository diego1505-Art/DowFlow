import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { I18nProvider } from "@/languages";
import type { LocalServerStatus as Status } from "../../electron/local-server";
import LocalServerStatus from "./LocalServerStatus";

(
  globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

const status = (overrides: Partial<Status> = {}): Status => ({
  state: "ready",
  origin: "http://127.0.0.1:8765",
  owned: false,
  pid: null,
  restarts: 0,
  ...overrides,
});

describe("LocalServerStatus", () => {
  let mounts: { host: HTMLElement; root: Root }[] = [];

  beforeEach(() => {
    mounts = [];
    window.localStorage.setItem("liner_locale", "fr");
  });

  afterEach(async () => {
    for (const { host, root } of mounts) {
      await act(async () => {
        root.unmount();
      });
      host.remove();
    }
    delete (window as { linerElectron?: unknown }).linerElectron;
    window.localStorage.clear();
    vi.restoreAllMocks();
  });

  async function render(next: Status) {
    const retryLocalServer = vi.fn().mockResolvedValue(status());
    let push: (next: Status) => void = () => {};
    (window as { linerElectron?: unknown }).linerElectron = {
      localServerStatus: vi.fn().mockResolvedValue(next),
      onLocalServerStatus: vi.fn((callback: (next: Status) => void) => {
        push = callback;
        return () => {};
      }),
      retryLocalServer,
    };
    const host = document.createElement("div");
    document.body.appendChild(host);
    const root = createRoot(host);
    mounts.push({ host, root });
    await act(async () => {
      root.render(
        <I18nProvider>
          <LocalServerStatus />
        </I18nProvider>,
      );
      await Promise.resolve();
    });
    return { host, retryLocalServer, push: (update: Status) => push(update) };
  }

  it("stays silent while the server is ready", async () => {
    const { host } = await render(status({ state: "ready", owned: false }));

    expect(host.querySelector('[role="status"]')).toBeNull();
    expect(host.textContent).toBe("");
  });

  it("stays silent while the server is starting", async () => {
    const { host } = await render(status({ state: "starting" }));

    expect(host.querySelector('[role="status"]')).toBeNull();
  });

  it("shows an error with a working Retry button", async () => {
    const { host, retryLocalServer } = await render(
      status({ state: "error", message: "Le serveur local ne répond plus." }),
    );

    const pill = host.querySelector('[role="status"]');
    expect(pill).not.toBeNull();
    expect(pill?.getAttribute("title")).toBe(
      "Le serveur local ne répond plus.",
    );
    expect(host.textContent).toContain("Erreur du serveur local");
    const button = host.querySelector("button");
    expect(button?.textContent).toBe("Réessayer");

    await act(async () => {
      button?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      await Promise.resolve();
    });
    expect(retryLocalServer).toHaveBeenCalledTimes(1);
    expect(host.querySelector('[role="status"]')).toBeNull();
  });

  it("shows a stopped server with a Retry button", async () => {
    const { host } = await render(status({ state: "stopped" }));

    expect(host.textContent).toContain("Serveur local arrêté");
    expect(host.querySelector("button")?.textContent).toBe("Réessayer");
  });

  it("reacts to a live error and clears when the server is ready again", async () => {
    const { host, push } = await render(status());

    expect(host.querySelector('[role="status"]')).toBeNull();
    await act(async () => {
      push(status({ state: "error" }));
    });
    expect(host.querySelector('[role="status"]')).not.toBeNull();
    await act(async () => {
      push(status());
    });
    expect(host.querySelector('[role="status"]')).toBeNull();
  });

  it("keeps the alert visible while Retry starts the server", async () => {
    const { host, retryLocalServer, push } = await render(
      status({ state: "error" }),
    );
    let finish: (next: Status) => void = () => {};
    retryLocalServer.mockReturnValueOnce(
      new Promise<Status>((resolve) => {
        finish = resolve;
      }),
    );
    const button = host.querySelector("button");

    await act(async () => {
      button?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    expect(host.querySelector('[role="status"]')).not.toBeNull();
    expect(button?.textContent).toBe("…");

    // The manager publishes "starting" before the retry promise settles.
    await act(async () => {
      push(status({ state: "starting" }));
    });
    expect(host.querySelector('[role="status"]')).not.toBeNull();

    await act(async () => {
      finish(status({ state: "starting" }));
      await Promise.resolve();
    });
    expect(host.querySelector('[role="status"]')).not.toBeNull();
    expect(host.querySelector("button")?.textContent).toBe("Réessayer");
  });

  it("keeps the error pill when Retry rejects", async () => {
    const { host, retryLocalServer } = await render(status({ state: "error" }));
    retryLocalServer.mockRejectedValueOnce(new Error("IPC unavailable"));
    const button = host.querySelector("button");

    await act(async () => {
      button?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      await Promise.resolve();
    });

    expect(host.querySelector('[role="status"]')).not.toBeNull();
    expect(host.querySelector("button")?.textContent).toBe("Réessayer");
  });
});
