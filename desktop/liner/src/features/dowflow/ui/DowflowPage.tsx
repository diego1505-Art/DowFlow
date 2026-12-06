import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "@/languages";
import { HEADER_HEIGHT } from "@/shared/lib/layout";
import type { LocalServerStatus as Status } from "../../../../electron/local-server";

const DEFAULT_ORIGIN = "http://127.0.0.1:8765";

function normalizeOrigin(origin: string): string {
  return origin.replace(/\/+$/, "");
}

/**
 * The DowFlow pages already exist: the local backend Liner starts mounts the
 * Flask application at its origin. This route only embeds that application, so
 * Video, Films and the menu keep using the exact same code and data as the
 * standalone DowFlow window instead of a second implementation.
 *
 * The menu's Music card posts dowflow:open-liner from inside the iframe: Liner
 * is already the app that card represents, so we go back to its home in this
 * window instead of opening another one.
 */
export default function DowflowPage() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const frameRef = useRef<HTMLIFrameElement | null>(null);
  const [status, setStatus] = useState<Status | null>(null);
  const [origin, setOrigin] = useState<string | null>(null);
  const [retrying, setRetrying] = useState(false);
  const [bridgeFailed, setBridgeFailed] = useState(false);

  useEffect(() => {
    const bridge = window.linerElectron;
    if (!bridge?.localServerStatus) {
      // Browser preview: the local server has its documented fixed origin.
      setOrigin(DEFAULT_ORIGIN);
      return;
    }

    let mounted = true;
    const apply = (next: Status) => {
      if (!mounted) return;
      setStatus(next);
      setBridgeFailed(false);
      setOrigin(next.state === "ready" ? normalizeOrigin(next.origin) : null);
    };

    void bridge
      .localServerStatus()
      .then(apply)
      .catch(() => {
        if (!mounted) return;
        // An unreachable bridge must show the retryable error, not a blank
        // iframe pointing at a port nobody confirmed as ready.
        setBridgeFailed(true);
        setOrigin(null);
      });
    const unsubscribe = bridge.onLocalServerStatus?.(apply);
    return () => {
      mounted = false;
      unsubscribe?.();
    };
  }, []);

  useEffect(() => {
    if (!origin) return;
    const onMessage = (event: MessageEvent) => {
      if (event.origin !== origin) return;
      if (event.source !== frameRef.current?.contentWindow) return;
      const data = event.data as { type?: unknown } | null;
      if (
        data &&
        typeof data === "object" &&
        data.type === "dowflow:open-liner"
      ) {
        navigate("/");
      }
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [navigate, origin]);

  const retry = useCallback(async () => {
    const bridge = window.linerElectron;
    if (!bridge?.retryLocalServer || retrying) return;
    setRetrying(true);
    setBridgeFailed(false);
    try {
      const next = await bridge.retryLocalServer();
      setStatus(next);
      setOrigin(next.state === "ready" ? normalizeOrigin(next.origin) : null);
    } catch {
      // The bridge can fail before it reports a status; keep the page on the
      // error screen so the user can try again instead of an unhandled error.
      setBridgeFailed(true);
      setOrigin(null);
    } finally {
      setRetrying(false);
    }
  }, [retrying]);

  if (!origin) {
    const failed =
      bridgeFailed || status?.state === "error" || status?.state === "stopped";
    return (
      <div
        className="flex h-full w-full items-center justify-center"
        style={{ paddingTop: HEADER_HEIGHT }}
      >
        <div className="flex flex-col items-center gap-3 text-center">
          <p className="m-0 text-label text-text-secondary">
            {failed
              ? t("common.local_server.error")
              : t("common.local_server.starting")}
          </p>
          <div className="flex items-center gap-2">
            {failed && (
              <button
                type="button"
                onClick={() => void retry()}
                disabled={retrying}
                className="cursor-pointer rounded-full border border-border-primary/40 bg-transparent px-3 py-1 text-[11px] font-[600] text-text-primary transition-colors hover:bg-border-alpha-14 disabled:cursor-wait disabled:opacity-60"
              >
                {retrying ? "…" : t("common.local_server.retry")}
              </button>
            )}
            <button
              type="button"
              data-testid="dowflow-back-to-music"
              onClick={() => navigate("/")}
              className="cursor-pointer rounded-full border border-border-primary/40 bg-transparent px-3 py-1 text-[11px] font-[600] text-text-primary transition-colors hover:bg-border-alpha-14"
            >
              {t("common.back")}
            </button>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div
      className="h-full w-full overflow-hidden rounded-item bg-bg-canvas"
      style={{ paddingTop: HEADER_HEIGHT }}
    >
      <iframe
        ref={frameRef}
        src={`${origin}/`}
        title="DowFlow"
        className="h-full w-full border-0 bg-bg-canvas"
        allow="fullscreen; autoplay; clipboard-write"
      />
    </div>
  );
}
