/**
 * Owns the single DowFlow local server started by the Electron shell.
 *
 * The server is the only backend entry point.  It is started on loopback with
 * a per-launch desktop token, probed until /api/server/health answers, and
 * stopped through its authenticated shutdown route.  Only a child this manager
 * spawned is ever signalled; an already-running server is attached, never
 * killed.
 */
import {
  spawn,
  execFile,
  execFileSync,
  type ChildProcess,
} from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import net from "node:net";
import path from "node:path";

export const LOCAL_SERVER_ORIGIN = "http://127.0.0.1:8765";
export const LOCAL_SERVER_HOST = "127.0.0.1";
export const LOCAL_SERVER_PORT = 8765;
export const HEALTH_URL = `${LOCAL_SERVER_ORIGIN}/api/server/health`;
export const SHUTDOWN_URL = `${LOCAL_SERVER_ORIGIN}/api/server/shutdown`;

export type LocalServerState = "starting" | "ready" | "error" | "stopped";

export interface LocalServerStatus {
  state: LocalServerState;
  origin: string;
  owned: boolean;
  pid: number | null;
  message?: string;
  restarts: number;
}

export interface LocalServerOptions {
  projectRoot: string;
  resourcesPath?: string;
  packaged?: boolean;
  dataRoot?: string;
  logFile?: string;
  timeoutMs?: number;
  /** Injected by tests, or by a shell that already knows the backend build. */
  expectedBuildId?: string;
  /**
   * True when Liner was opened from the DowFlow menu: the menu's central
   * server is a legitimate backend even when its build id differs, or when
   * this Music build ships no backend to compare it with.  Normal launches
   * keep rejecting an older external build.
   */
  allowExternalBuild?: boolean;
  /** Injected in tests; production uses global fetch. */
  fetchImpl?: typeof fetch;
  /** Injected in tests; production kills the Windows process tree. */
  killProcessTree?: (pid: number) => Promise<void>;
}

interface LaunchCommand {
  command: string;
  args: string[];
  cwd: string;
}

const TOKEN_ENV = "DOWFLOW_DESKTOP_TOKEN";

export function createDesktopSessionToken(): string {
  return crypto.randomBytes(32).toString("base64url");
}

/**
 * Stop a child and every process it started.
 *
 * On Windows the virtual-environment python.exe is a redirector: killing it
 * alone leaves the real interpreter (and its port) running.  taskkill /T
 * closes the whole tree.
 */
export function killProcessTree(
  pid: number,
  run: typeof execFile = execFile,
): Promise<void> {
  if (process.platform !== "win32") {
    try {
      process.kill(pid);
    } catch {
      // Already gone.
    }
    return Promise.resolve();
  }
  return new Promise<void>((resolve) => {
    run(
      "taskkill",
      ["/PID", String(pid), "/T", "/F"],
      { windowsHide: true, timeout: 5_000 },
      () => resolve(),
    );
  });
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function portIsOpen(
  host = LOCAL_SERVER_HOST,
  port = LOCAL_SERVER_PORT,
  timeoutMs = 350,
): Promise<boolean> {
  return await new Promise((resolve) => {
    const socket = net.createConnection({ host, port });
    let settled = false;
    const finish = (open: boolean) => {
      if (settled) return;
      settled = true;
      socket.destroy();
      resolve(open);
    };
    socket.setTimeout(timeoutMs);
    socket.once("connect", () => finish(true));
    socket.once("timeout", () => finish(false));
    socket.once("error", () => finish(false));
  });
}

export function resolveLocalServerCommand(options: {
  projectRoot: string;
  resourcesPath?: string;
  packaged?: boolean;
}): LaunchCommand {
  const { projectRoot, resourcesPath, packaged } = options;
  if (packaged) {
    const backendDir = path.join(resourcesPath ?? projectRoot, "backend");
    const names =
      process.platform === "win32"
        ? ["DowFlow.exe", "DowFlow-Music.exe"]
        : ["DowFlow", "DowFlow-Music"];
    const executable = names
      .map((name) => path.join(backendDir, name))
      .find((candidate) => fs.existsSync(candidate));
    if (!executable) {
      throw new Error(
        "Le backend embarqué est introuvable dans resources/backend. Réinstalle DowFlow.",
      );
    }
    return { command: executable, args: ["--server"], cwd: backendDir };
  }
  const configured = process.env.DOWFLOW_PYTHON?.trim();
  const candidates = [
    configured,
    path.join(projectRoot, ".venv", "Scripts", "python.exe"),
    path.join(projectRoot, ".venv", "bin", "python"),
    process.platform === "win32" ? "python.exe" : "python3",
    "python",
  ].filter((value): value is string => Boolean(value));
  const python =
    candidates.find(
      (candidate) => path.isAbsolute(candidate) && fs.existsSync(candidate),
    ) ??
    candidates.find((candidate) => !path.isAbsolute(candidate)) ??
    "python";
  return {
    command: python,
    args: ["-m", "dowflow_local_server"],
    cwd: projectRoot,
  };
}

/**
 * Ask the exact backend this manager will launch for its build id.
 *
 * A source checkout answers through ``config.get_runtime_build_id``; a
 * packaged backend answers through its ``--build-id`` entry point.  Normal
 * launches verify the exact backend before attaching; a Music launched from
 * the DowFlow menu skips this probe and trusts that menu's server instead.
 */
export function resolveLocalServerBuildId(options: {
  projectRoot: string;
  resourcesPath?: string;
  packaged?: boolean;
}): string {
  const command = resolveLocalServerCommand(options);
  const args = options.packaged
    ? ["--build-id"]
    : [
        "-c",
        "from config import get_runtime_build_id; print(get_runtime_build_id())",
      ];
  let output: string;
  try {
    output = String(
      execFileSync(command.command, args, {
        cwd: command.cwd,
        encoding: "utf-8",
        timeout: 30_000,
        windowsHide: true,
        env: { ...process.env, PYTHONIOENCODING: "utf-8" },
      }),
    ).trim();
  } catch (error) {
    throw new Error(
      `Impossible de calculer le build id du backend : ${
        error instanceof Error ? error.message : String(error)
      }`,
    );
  }
  if (!/^[0-9a-f]{16}$/.test(output)) {
    throw new Error(`Build id de backend invalide : ${output || "(vide)"}`);
  }
  return output;
}

export function buildLocalServerEnvironment(
  base: NodeJS.ProcessEnv,
  options: {
    token: string;
    dataRoot?: string;
    parentPid?: number;
  },
): NodeJS.ProcessEnv {
  const environment: NodeJS.ProcessEnv = {
    ...base,
    PYTHONUNBUFFERED: "1",
    PYTHONIOENCODING: "utf-8",
    DOWFLOW_LOCAL_SERVER: "1",
    DOWFLOW_LOCAL_SERVER_HOST: LOCAL_SERVER_HOST,
    DOWFLOW_LOCAL_SERVER_PORT: String(LOCAL_SERVER_PORT),
    DOWFLOW_DESKTOP_TOKEN: options.token,
    DOWFLOW_PARENT_PID: String(options.parentPid ?? process.pid),
  };
  if (options.dataRoot) {
    environment.DOWFLOW_DATA_ROOT = options.dataRoot;
    environment.DOWFLOW_DESKTOP_SHELL = "electron";
  }
  return environment;
}

export class LocalServerManager {
  private readonly origin = LOCAL_SERVER_ORIGIN;
  private readonly timeoutMs: number;
  private readonly fetchImpl: typeof fetch;
  private readonly killTree: (pid: number) => Promise<void>;
  private readonly logFile?: string;
  private readonly token: string;
  private expectedBuild: string | null = null;
  private expectedBuildError: string | null = null;
  private child: ChildProcess | null = null;
  private owned = false;
  private starting: Promise<LocalServerStatus> | null = null;
  private stopping = false;
  private monitor: ReturnType<typeof setInterval> | null = null;
  private externalWait: ReturnType<typeof setInterval> | null = null;
  private restarts = 0;
  private lastRestartAt = 0;
  private status: LocalServerStatus = {
    state: "stopped",
    origin: LOCAL_SERVER_ORIGIN,
    owned: false,
    pid: null,
    restarts: 0,
  };
  private readonly listeners = new Set<(status: LocalServerStatus) => void>();

  constructor(private readonly options: LocalServerOptions) {
    this.timeoutMs = options.timeoutMs ?? 45_000;
    this.fetchImpl = options.fetchImpl ?? fetch;
    this.killTree = options.killProcessTree ?? killProcessTree;
    this.logFile = options.logFile;
    this.token = process.env[TOKEN_ENV]?.trim() || createDesktopSessionToken();
    process.env[TOKEN_ENV] = this.token;
    process.env.DOWFLOW_BACKEND_URL = LOCAL_SERVER_ORIGIN;
  }

  getStatus(): LocalServerStatus {
    return { ...this.status };
  }

  onStatus(listener: (status: LocalServerStatus) => void): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  private publish(
    state: LocalServerState,
    message?: string,
    owned = this.owned,
  ): LocalServerStatus {
    this.status = {
      ...this.status,
      state,
      owned,
      pid: this.child?.pid ?? null,
      message,
      restarts: this.restarts,
    };
    for (const listener of this.listeners) {
      try {
        listener(this.getStatus());
      } catch {
        // A renderer listener must not break lifecycle handling.
      }
    }
    return this.getStatus();
  }

  private async health(): Promise<"central" | "foreign" | "down"> {
    try {
      const response = await this.fetchImpl(HEALTH_URL, {
        signal: AbortSignal.timeout(1_200),
      });
      if (!response.ok) return "foreign";
      const data = (await response.json()) as { service?: unknown };
      return data?.service === "DowFlow Local Server" ? "central" : "foreign";
    } catch {
      return (await portIsOpen()) ? "foreign" : "down";
    }
  }

  private getExpectedBuildId(): string {
    if (this.expectedBuild) return this.expectedBuild;
    if (this.expectedBuildError) throw new Error(this.expectedBuildError);
    try {
      this.expectedBuild =
        this.options.expectedBuildId?.trim() ||
        resolveLocalServerBuildId(this.options);
      return this.expectedBuild;
    } catch (error) {
      this.expectedBuildError =
        error instanceof Error ? error.message : String(error);
      throw error;
    }
  }

  private async existingBuildId(): Promise<string | null> {
    try {
      const response = await this.fetchImpl(`${this.origin}/api/status`, {
        signal: AbortSignal.timeout(1_200),
      });
      if (!response.ok) return null;
      const data = (await response.json()) as { build_id?: unknown };
      return typeof data?.build_id === "string" ? data.build_id : null;
    } catch {
      return null;
    }
  }

  private async verifyExistingBuild(): Promise<{
    ok: boolean;
    message?: string;
  }> {
    let expected: string;
    try {
      expected = this.getExpectedBuildId();
    } catch (error) {
      return {
        ok: false,
        message: error instanceof Error ? error.message : String(error),
      };
    }
    const actual = await this.existingBuildId();
    if (!actual) {
      return {
        ok: false,
        message:
          "Le serveur DowFlow déjà présent ne publie pas de build id vérifiable. " +
          "Fermez-le puis relancez DowFlow.",
      };
    }
    if (actual !== expected) {
      return {
        ok: false,
        message:
          `Un serveur DowFlow obsolète occupe déjà le port 8765 ` +
          `(build ${actual}, attendu ${expected}). Fermez-le puis relancez DowFlow.`,
      };
    }
    return { ok: true };
  }

  async start(): Promise<LocalServerStatus> {
    if (this.starting) return await this.starting;
    this.starting = this.startOnce().finally(() => {
      this.starting = null;
    });
    return await this.starting;
  }

  private async startOnce(): Promise<LocalServerStatus> {
    this.stopping = false;
    this.stopExternalWait();
    if (this.child && this.child.exitCode === null) {
      const state = await this.health();
      if (state === "central") {
        const verified = await this.verifyExistingBuild();
        if (verified.ok) {
          this.owned = true;
          this.startMonitor();
          return this.publish("ready", "Serveur local actif");
        }
        // This manager owns the child: stop only that known process and
        // spawn the current backend again.  An external server is never
        // killed (see the branch below).
        this.stopping = true;
        await this.stopChild();
        this.stopping = false;
      }
    }
    this.publish("starting", "Démarrage du serveur local…", false);
    const existing = await this.health();
    if (existing === "central") {
      if (this.options.allowExternalBuild) {
        // Liner was opened from the standalone menu.  That menu's central
        // server is the live DowFlow backend for this session, so attach
        // before any build-id probe: a Music build launched from the menu may
        // ship no backend to compute one, and the probe must not delay the
        // window the user is waiting for.
        this.owned = false;
        this.startMonitor();
        return this.publish(
          "ready",
          "Serveur local déjà actif (menu DowFlow)",
          false,
        );
      }
      const verified = await this.verifyExistingBuild();
      if (!verified.ok) {
        // The standalone DowFlow menu owns this port while it is open. Keep
        // watching: when the port is released, this Liner starts its own
        // bundled backend instead of staying on an error screen.
        this.startExternalWait();
        return this.publish(
          "error",
          verified.message ?? "Build id du serveur local non vérifiable.",
          false,
        );
      }
      this.owned = false;
      this.startMonitor();
      return this.publish(
        "ready",
        "Serveur local déjà actif (instance externe)",
        false,
      );
    }
    if (existing === "foreign") {
      return this.publish(
        "error",
        "Le port 8765 est déjà utilisé par un autre service. DowFlow ne l’a pas arrêté.",
        false,
      );
    }

    let command: LaunchCommand;
    try {
      command = resolveLocalServerCommand(this.options);
    } catch (error) {
      return this.publish(
        "error",
        error instanceof Error ? error.message : String(error),
        false,
      );
    }

    if (this.logFile) {
      try {
        fs.mkdirSync(path.dirname(this.logFile), { recursive: true });
      } catch {
        // A non-writable log must not prevent the server from starting.
      }
    }
    const log = this.logFile
      ? fs.createWriteStream(this.logFile, { flags: "a" })
      : null;
    let child: ChildProcess;
    try {
      child = spawn(command.command, command.args, {
        cwd: command.cwd,
        env: buildLocalServerEnvironment(process.env, {
          token: this.token,
          dataRoot: this.options.dataRoot,
        }),
        windowsHide: true,
        stdio: ["ignore", "pipe", "pipe"],
      });
    } catch (error) {
      return this.publish(
        "error",
        error instanceof Error ? error.message : String(error),
        false,
      );
    }
    this.child = child;
    this.owned = true;
    child.stdout?.on("data", (chunk: Buffer) => log?.write(chunk));
    child.stderr?.on("data", (chunk: Buffer) => log?.write(chunk));
    child.once("error", (error) => {
      log?.end();
      if (this.stopping) return;
      this.publish(
        "error",
        `Le serveur local n’a pas pu démarrer : ${error.message}`,
        false,
      );
    });
    child.once("exit", (code, signal) => {
      log?.end();
      if (this.child === child) this.child = null;
      if (this.stopping) return;
      this.owned = false;
      const detail = signal ? `signal ${signal}` : `code ${code ?? "inconnu"}`;
      this.publish(
        "error",
        `Le serveur local s’est arrêté (${detail}).`,
        false,
      );
      void this.scheduleRestart();
    });

    const deadline = Date.now() + this.timeoutMs;
    while (Date.now() < deadline) {
      if (child.exitCode !== null) {
        return this.getStatus();
      }
      if ((await this.health()) === "central") {
        this.startMonitor();
        return this.publish("ready", "Serveur local actif", true);
      }
      await sleep(250);
    }
    this.stopping = true;
    await this.stopChild();
    this.stopping = false;
    return this.publish(
      "error",
      `Le serveur local n’a pas répondu dans les ${Math.round(this.timeoutMs / 1000)} s.`,
      false,
    );
  }

  private startMonitor(): void {
    if (this.monitor) return;
    this.monitor = setInterval(() => {
      if (this.stopping || this.status.state !== "ready") return;
      void this.health().then((state) => {
        if (state !== "central" && !this.stopping) {
          this.publish("error", "Le serveur local ne répond plus.", this.owned);
          void this.scheduleRestart();
        }
      });
    }, 5_000);
    this.monitor.unref?.();
  }

  private stopMonitor(): void {
    if (!this.monitor) return;
    clearInterval(this.monitor);
    this.monitor = null;
  }

  private startExternalWait(): void {
    if (this.externalWait) return;
    this.externalWait = setInterval(() => {
      if (this.stopping) return;
      void this.health().then((state) => {
        if (this.stopping) return;
        if (state === "down") {
          this.stopExternalWait();
          this.restarts = 0;
          this.lastRestartAt = 0;
          void this.start();
          return;
        }
        if (state === "foreign") {
          this.stopExternalWait();
          this.publish(
            "error",
            "Le port 8765 est déjà utilisé par un autre service. DowFlow ne l’a pas arrêté.",
            false,
          );
        }
      });
    }, 1_000);
    this.externalWait.unref?.();
  }

  private stopExternalWait(): void {
    if (!this.externalWait) return;
    clearInterval(this.externalWait);
    this.externalWait = null;
  }

  private async scheduleRestart(): Promise<void> {
    if (this.stopping) return;
    const now = Date.now();
    if (now - this.lastRestartAt > 120_000) this.restarts = 0;
    if (this.restarts >= 3) {
      this.publish(
        "error",
        "Le serveur local a échoué trois fois. Utilise « Réessayer » pour le relancer.",
        this.owned,
      );
      return;
    }
    this.restarts += 1;
    this.lastRestartAt = now;
    await sleep(Math.min(5_000, 750 * this.restarts));
    if (this.stopping) return;
    await this.start();
  }

  async retry(): Promise<LocalServerStatus> {
    this.restarts = 0;
    this.lastRestartAt = 0;
    this.stopMonitor();
    this.stopExternalWait();
    this.stopping = true;
    await this.stopChild();
    this.stopping = false;
    return await this.start();
  }

  private async stopChild(): Promise<void> {
    const child = this.child;
    if (!child || child.exitCode !== null) {
      this.child = null;
      this.owned = false;
      return;
    }
    try {
      await this.fetchImpl(SHUTDOWN_URL, {
        method: "POST",
        headers: { "X-DowFlow-Desktop": this.token },
        signal: AbortSignal.timeout(1_500),
      });
    } catch {
      // The child may already be gone or not expose shutdown.
    }
    if (await this.waitForExit(child, 3_000)) {
      this.child = null;
      this.owned = false;
      return;
    }
    if (process.platform === "win32" && child.pid) {
      await this.killTree(child.pid);
    } else {
      try {
        child.kill();
      } catch {
        // Already gone.
      }
    }
    if (await this.waitForExit(child, 1_000)) {
      this.child = null;
      this.owned = false;
      return;
    }
    this.child = null;
    this.owned = false;
  }

  private async waitForExit(
    child: ChildProcess,
    timeoutMs: number,
  ): Promise<boolean> {
    if (child.exitCode !== null) return true;
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      if (child.exitCode !== null) return true;
      await sleep(100);
    }
    return child.exitCode !== null;
  }

  async stop(): Promise<void> {
    if (this.stopping) return;
    this.stopping = true;
    this.stopMonitor();
    this.stopExternalWait();
    if (this.owned) await this.stopChild();
    else {
      this.child = null;
      this.owned = false;
    }
    this.publish("stopped", "Serveur local arrêté", false);
  }

  /** True only when this manager owns a process that is still running. */
  ownsRunningChild(): boolean {
    return this.owned && Boolean(this.child && this.child.exitCode === null);
  }
}
