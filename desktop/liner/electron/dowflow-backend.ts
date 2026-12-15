/**
 * HTTP access to the one DowFlow entry point.
 *
 * The Electron main process never scans the historical 5001–5010 range any
 * more: the local server on 127.0.0.1:8765 is the only backend.  A desktop
 * token protects the lifecycle endpoints; it stays in the main process and is
 * never exposed through the preload bridge.
 */
const ORIGIN = "http://127.0.0.1:8765";

function desktopHeaders(
  extra?: Record<string, string>,
): Record<string, string> {
  const token = process.env.DOWFLOW_DESKTOP_TOKEN?.trim();
  return {
    ...(token ? { "X-DowFlow-Desktop": token } : {}),
    ...extra,
  };
}

export async function findDowflowBackend(): Promise<string | null> {
  try {
    const response = await fetch(`${ORIGIN}/api/server/health`, {
      headers: desktopHeaders({ accept: "application/json" }),
      signal: AbortSignal.timeout(1_200),
    });
    if (!response.ok) return null;
    const health = (await response.json()) as { service?: unknown };
    return health?.service === "DowFlow Local Server" ? ORIGIN : null;
  } catch {
    return null;
  }
}

/** Ask DowFlow to write the missing cover art in its Music folder. */
export async function requestDowflowCoverBackfill(): Promise<number> {
  const backend = await findDowflowBackend();
  if (!backend) return 0;
  try {
    const response = await fetch(`${backend}/api/music/covers`, {
      method: "POST",
      headers: desktopHeaders(),
      // The first backfill searches artwork for every track of the folder.
      signal: AbortSignal.timeout(300_000),
    });
    if (!response.ok) return 0;
    const data = (await response.json()) as { created?: unknown };
    return typeof data.created === "number" ? data.created : 0;
  } catch {
    return 0;
  }
}

/** Absolute path of DowFlow's Music folder, or null when DowFlow is offline. */
export async function findDowflowMusicFolder(): Promise<string | null> {
  const backend = await findDowflowBackend();
  if (!backend) return null;
  try {
    const response = await fetch(`${backend}/api/music/folder`, {
      headers: desktopHeaders(),
      signal: AbortSignal.timeout(1_500),
    });
    if (!response.ok) return null;
    const data = (await response.json()) as {
      success?: boolean;
      path?: unknown;
    };
    return data.success === true &&
      typeof data.path === "string" &&
      data.path.trim().length > 0
      ? data.path
      : null;
  } catch {
    return null;
  }
}

export { desktopHeaders };
