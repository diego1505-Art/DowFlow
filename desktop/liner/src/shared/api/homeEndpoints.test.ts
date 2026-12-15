import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// Keep the api module light in jsdom: the route checks below only need the
// request layer, not the catalog, player or telemetry graph.
vi.mock("./clientCatalog", () => ({ clientCatalog: {} }));
vi.mock("./localImports", () => ({ getLocalImportHandler: () => ({}) }));
vi.mock("./requestSigner", () => ({
  signApiRequest: async () => ({}),
  syncServerTime: vi.fn(),
}));
vi.mock("./proofOfWorkRunner", () => ({ solvePow: vi.fn() }));
vi.mock("./edgeKey", () => ({ refreshEdgeKey: vi.fn() }));
vi.mock("./humanCheck", () => ({
  isHumanCheckMode: () => false,
  runHumanCheck: vi.fn(),
}));
vi.mock("@/shared/media/lyrics/lrclib", () => ({
  searchLrclibLyrics: vi.fn(),
  streamLrclibLyrics: vi.fn(),
}));
vi.mock("@/shared/telemetry", () => ({
  telemetry: { trackNetwork: vi.fn() },
}));
vi.mock("@/features/player/store/playerStore", () => ({
  usePlayerStore: { getState: () => ({ currentTrack: null }) },
}));
vi.mock("@/shared/ui/Toast", () => ({ showToast: vi.fn() }));
vi.mock("@/languages", () => ({
  createTranslatorSync: () => (key: string) => key,
  getStoredLocale: () => "en",
}));
vi.mock("@/features/connectivity", () => ({
  connectionToastsMuted: () => true,
  isConnectivityFailure: () => false,
  isPlaybackPath: () => false,
  recordConnectivityFailure: vi.fn(),
  statusOf: () => 0,
  stripQuery: (path: string) => path,
}));
vi.mock("@/features/connectivity/engine/offlineController", () => ({
  enterOfflineMode: vi.fn(),
}));

const requested: string[] = [];

function jsonResponse(payload: unknown): Response {
  return {
    ok: true,
    status: 200,
    statusText: "OK",
    headers: {
      get: (name: string) =>
        name.toLowerCase() === "date" ? new Date().toUTCString() : null,
    },
    json: async () => payload,
  } as unknown as Response;
}

describe("home feed endpoints", () => {
  beforeEach(() => {
    requested.length = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        requested.push(String(input));
        return jsonResponse({ items: [] });
      }),
    );
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("uses the current charts, mixes and history routes of the api", async () => {
    const { api } = await import("./api");

    await api.getPopularTracks("7d", 20);
    await api.getPopularAlbums("7d", 40);
    await api.getMostSaved("all", 20);
    await api.getDailyMixes();
    await api.getHistory(undefined, 20);
    await api.recordPlaybackEvent({
      playbackSessionId: "playback-1",
      listeningSessionId: "listen-1",
      trackId: "track-1",
      playedDurationMs: 1000,
      completionRate: 0.5,
    });

    expect(
      requested.map((url) => {
        const parsed = new URL(url);
        return `${parsed.pathname}${parsed.search}`;
      }),
    ).toEqual([
      "/v1/charts/tracks?window=7d&limit=20",
      "/v1/charts/albums?window=7d&limit=40",
      "/v1/charts/saved?type=all&limit=20",
      "/v1/me/mixes",
      "/v1/me/history?limit=20",
      "/v1/me/history",
    ]);
  });
});
