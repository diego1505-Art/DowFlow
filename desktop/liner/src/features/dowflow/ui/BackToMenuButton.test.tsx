import React, { act } from "react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { BackToMenuButton } from "./BackToMenuButton";

(
  globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

describe("BackToMenuButton", () => {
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
  });

  it("links back to the DowFlow menu", async () => {
    await act(async () => {
      root.render(
        <MemoryRouter>
          <BackToMenuButton />
        </MemoryRouter>,
      );
    });

    const link = container.querySelector("a");
    expect(link?.getAttribute("href")).toBe("/dowflow");
  });
});
