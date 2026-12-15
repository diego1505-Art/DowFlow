import { describe, expect, it, vi } from "vitest";
import {
  buildLocalServerEnvironment,
  createDesktopSessionToken,
  killProcessTree,
  LOCAL_SERVER_ORIGIN,
  LocalServerManager,
  resolveLocalServerCommand,
  type LocalServerStatus,
} from "./local-server";

function centralResponse(): Response {
  return new Response(
    JSON.stringify({ status: "ok", service: "DowFlow Local Server" }),
    { status: 200, headers: { "content-type": "application/json" } },
  );
}

function statusResponse(buildId = "current-build"): Response {
  return new Response(JSON.stringify({ build_id: buildId }), {
    status: 200,
    headers: { "content-type": "application/json" },
  });
}

function centralFetch(buildId = "current-build") {
  return vi.fn(async (input: RequestInfo | URL) =>
    String(input).endsWith("/api/status")
      ? statusResponse(buildId)
      : centralResponse(),
  );
}

describe("local server lifecycle", () => {
  it("creates an unpredictable per-launch desktop token", () => {
    const first = createDesktopSessionToken();
    const second = createDesktopSessionToken();
    expect(first.length).toBeGreaterThanOrEqual(32);
    expect(first).not.toBe(second);
  });

  it("passes the token only in the child environment", () => {
    const environment = buildLocalServerEnvironment(
      { PATH: "test-path" },
      { token: "secret-token", dataRoot: "C:/temp/dowflow", parentPid: 42 },
    );
    expect(environment.DOWFLOW_DESKTOP_TOKEN).toBe("secret-token");
    expect(environment.DOWFLOW_LOCAL_SERVER).toBe("1");
    expect(environment.DOWFLOW_LOCAL_SERVER_HOST).toBe("127.0.0.1");
    expect(environment.DOWFLOW_LOCAL_SERVER_PORT).toBe("8765");
    expect(environment.DOWFLOW_DATA_ROOT).toBe("C:/temp/dowflow");
    expect(environment.DOWFLOW_DESKTOP_SHELL).toBe("electron");
    expect(environment.DOWFLOW_PARENT_PID).toBe("42");
  });

  it("starts the Python module in source mode", () => {
    const command = resolveLocalServerCommand({
      projectRoot: process.cwd(),
      packaged: false,
    });
    expect(command.args).toEqual(["-m", "dowflow_local_server"]);
    expect(command.cwd).toBe(process.cwd());
  });

  it("attaches to an existing central server instead of spawning a second one", async () => {
    const fetchImpl = centralFetch();
    const manager = new LocalServerManager({
      projectRoot: process.cwd(),
      packaged: false,
      expectedBuildId: "current-build",
      fetchImpl: fetchImpl as unknown as typeof fetch,
    });
    const status = await manager.start();
    expect(status.state).toBe("ready");
    expect(status.owned).toBe(false);
    expect(status.origin).toBe(LOCAL_SERVER_ORIGIN);
    expect(status.pid).toBeNull();
    await manager.stop();
  });

  it("does not shut down a server it did not start", async () => {
    const fetchImpl = centralFetch();
    const manager = new LocalServerManager({
      projectRoot: process.cwd(),
      packaged: false,
      expectedBuildId: "current-build",
      fetchImpl: fetchImpl as unknown as typeof fetch,
    });
    await manager.start();
    fetchImpl.mockClear();
    await manager.stop();
    const calls = fetchImpl.mock.calls.map(([url]) => String(url));
    expect(calls.some((url) => url.endsWith("/api/server/shutdown"))).toBe(
      false,
    );
  });

  it("attaches to the menu's central server across editions when opened from the menu", async () => {
    const manager = new LocalServerManager({
      projectRoot: process.cwd(),
      packaged: false,
      expectedBuildId: "current-build",
      allowExternalBuild: true,
      fetchImpl: centralFetch("menu-build") as unknown as typeof fetch,
    });

    const status = await manager.start();

    expect(status.state).toBe("ready");
    expect(status.owned).toBe(false);
    expect(status.message).toContain("menu DowFlow");
    await manager.stop();
  });

  it("attaches from the menu even without a local backend to compare builds", async () => {
    const fetchImpl = centralFetch("menu-build");
    const manager = new LocalServerManager({
      projectRoot: process.cwd(),
      // A Music build launched from the menu ships no resources/backend, so
      // resolving its own build id fails before any comparison can happen.
      packaged: true,
      resourcesPath: `${process.cwd()}/missing-resources`,
      allowExternalBuild: true,
      fetchImpl: fetchImpl as unknown as typeof fetch,
    });

    const status = await manager.start();

    expect(status.state).toBe("ready");
    expect(status.owned).toBe(false);
    expect(status.message).toContain("menu DowFlow");
    // The menu's server is trusted immediately: no build-id probe may delay
    // the window the user is waiting for.
    const calls = fetchImpl.mock.calls.map(([url]) => String(url));
    expect(calls.some((url) => url.endsWith("/api/status"))).toBe(false);
    await manager.stop();
  });

  it("keeps refusing the menu server when no menu launched this instance", async () => {
    const manager = new LocalServerManager({
      projectRoot: process.cwd(),
      packaged: true,
      resourcesPath: `${process.cwd()}/missing-resources`,
      fetchImpl: centralFetch("menu-build") as unknown as typeof fetch,
    });

    const status = await manager.start();

    expect(status.state).toBe("error");
    expect(status.owned).toBe(false);
    await manager.stop();
  });

  it("refuses to attach to a central server with an older build", async () => {
    const fetchImpl = centralFetch("old-build");
    const manager = new LocalServerManager({
      projectRoot: process.cwd(),
      packaged: false,
      expectedBuildId: "current-build",
      fetchImpl: fetchImpl as unknown as typeof fetch,
    });
    const status = await manager.start();
    expect(status.state).toBe("error");
    expect(status.owned).toBe(false);
    expect(status.message).toContain("obsolète");
    const calls = fetchImpl.mock.calls.map(([url]) => String(url));
    expect(calls.some((url) => url.endsWith("/api/server/shutdown"))).toBe(
      false,
    );
    await manager.stop();
  });

  it("kills the whole Windows process tree when the graceful stop fails", async () => {
    const platform = process.platform;
    Object.defineProperty(process, "platform", { value: "win32" });
    try {
      const killTree = vi.fn(async () => {});
      const manager = new LocalServerManager({
        projectRoot: process.cwd(),
        packaged: false,
        expectedBuildId: "current-build",
        fetchImpl: vi.fn(
          async () => new Response(null, { status: 204 }),
        ) as unknown as typeof fetch,
        killProcessTree: killTree,
      });
      const child = {
        pid: 999999,
        exitCode: null as number | null,
        kill: vi.fn(),
        once: vi.fn(),
        stdout: null,
        stderr: null,
      };
      const internals = manager as any;
      internals.child = child;
      internals.owned = true;
      const waitForExit = vi
        .spyOn(internals, "waitForExit")
        .mockResolvedValueOnce(false)
        .mockResolvedValueOnce(true);

      await manager.stop();

      expect(waitForExit).toHaveBeenCalledTimes(2);
      expect(killTree).toHaveBeenCalledWith(999999);
      expect(child.kill).not.toHaveBeenCalled();
    } finally {
      Object.defineProperty(process, "platform", { value: platform });
    }
  });

  it("uses taskkill /T on Windows instead of killing only the redirector", async () => {
    const platform = process.platform;
    Object.defineProperty(process, "platform", { value: "win32" });
    try {
      const run = vi.fn(
        (
          _command: string,
          _args: readonly string[],
          _options: unknown,
          callback?: (
            error: Error | null,
            stdout: string,
            stderr: string,
          ) => void,
        ) => callback?.(null, "", ""),
      );
      await killProcessTree(999999, run as any);
      expect(run).toHaveBeenCalledWith(
        "taskkill",
        ["/PID", "999999", "/T", "/F"],
        { windowsHide: true, timeout: 5_000 },
        expect.any(Function),
      );
    } finally {
      Object.defineProperty(process, "platform", { value: platform });
    }
  });

  it("starts its own backend when a rejected external server frees the port", async () => {
    vi.useFakeTimers();
    try {
      const manager = new LocalServerManager({
        projectRoot: process.cwd(),
        packaged: false,
        expectedBuildId: "current-build",
        fetchImpl: centralFetch("old-build") as unknown as typeof fetch,
      });
      const status = await manager.start();
      expect(status.state).toBe("error");

      const internals = manager as unknown as {
        health: () => Promise<"central" | "foreign" | "down">;
        start: () => Promise<LocalServerStatus>;
      };
      const health = vi.spyOn(internals, "health").mockResolvedValue("down");
      const start = vi
        .spyOn(internals, "start")
        .mockResolvedValue(manager.getStatus());

      await vi.advanceTimersByTimeAsync(1_000);

      expect(health).toHaveBeenCalled();
      expect(start).toHaveBeenCalled();
      await manager.stop();
    } finally {
      vi.useRealTimers();
    }
  });
});
