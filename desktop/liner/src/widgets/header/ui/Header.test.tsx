import React, { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createRoot } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import Header from "./Header";

(
  globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

function renderHeader(path: string) {
  const container = document.createElement("div");
  document.body.appendChild(container);
  const root = createRoot(container);
  return { container, root, path };
}

describe("Header", () => {
  let mounted: ReturnType<typeof renderHeader>;

  beforeEach(() => {
    mounted = renderHeader("/dowflow");
  });

  afterEach(async () => {
    await act(async () => {
      mounted.root.unmount();
    });
    mounted.container.remove();
    vi.restoreAllMocks();
  });

  it("leaves history navigation out of the DowFlow menu", async () => {
    await act(async () => {
      mounted.root.render(
        <MemoryRouter initialEntries={[mounted.path]}>
          <Header />
        </MemoryRouter>,
      );
    });

    expect(
      mounted.container.querySelector('[data-testid="history-nav-island"]'),
    ).toBeNull();
  });

  it("keeps history navigation on the Music pages", async () => {
    await act(async () => {
      mounted.root.render(
        <MemoryRouter initialEntries={["/library"]}>
          <Header />
        </MemoryRouter>,
      );
    });

    expect(
      mounted.container.querySelector('[data-testid="history-nav-island"]'),
    ).not.toBeNull();
  });
});
