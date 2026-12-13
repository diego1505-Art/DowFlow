import { useEffect, useRef, useState } from "react";
import { useTranslation } from "@/languages";
import type { LocalServerStatus as Status } from "../../electron/local-server";

// This pill is an alert, not a permanent badge.  A healthy local server needs
// no screen space: the ready/starting states are silent, and only an error or
// a stopped server is shown with the Retry button.
export default function LocalServerStatus() {
  const { t } = useTranslation();
  const [status, setStatus] = useState<Status | null>(null);
  const [retrying, setRetrying] = useState(false);
  const retryingRef = useRef(false);
  const bridge = window.linerElectron;

  useEffect(() => {
    if (!bridge?.localServerStatus) return;
    let mounted = true;
    void bridge.localServerStatus().then((next) => {
      if (mounted) setStatus(next);
    });
    const unsubscribe = bridge.onLocalServerStatus?.((next) => {
      if (!mounted) return;
      // Retry publishes "starting" at once. Keep the alert (and its progress
      // label) until the server reports a real result.
      if (retryingRef.current && next.state === "starting") return;
      setStatus(next);
    });
    return () => {
      mounted = false;
      unsubscribe?.();
    };
  }, [bridge]);

  if (!bridge?.localServerStatus || status === null) return null;
  const state = status.state;
  if (state !== "error" && state !== "stopped") return null;

  const retry = async () => {
    if (!bridge.retryLocalServer || retrying) return;
    retryingRef.current = true;
    setRetrying(true);
    try {
      const next = await bridge.retryLocalServer();
      if (next.state !== "starting") setStatus(next);
    } catch {
      // Keep the error pill; the next status event will update it.
    } finally {
      retryingRef.current = false;
      setRetrying(false);
    }
  };

  const label =
    state === "error"
      ? t("common.local_server.error")
      : t("common.local_server.stopped");
  const dot = state === "error" ? "bg-rose-400" : "bg-white/35";

  return (
    <div
      role="status"
      aria-live="polite"
      title={status.message || label}
      className="fixed bottom-3 left-3 z-[140] flex max-w-[min(420px,calc(100vw-24px))] items-center gap-2 rounded-full border border-white/10 bg-black/55 px-2.5 py-1.5 text-[11px] font-[600] text-white/80 backdrop-blur-md"
    >
      <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${dot}`} />
      <span className="truncate">{label}</span>
      <button
        type="button"
        onClick={() => void retry()}
        disabled={retrying}
        className="shrink-0 cursor-pointer rounded-full border border-white/20 bg-transparent px-2 py-0.5 text-[10.5px] text-white/90 hover:bg-white/10 disabled:cursor-wait disabled:opacity-60"
      >
        {retrying ? "…" : t("common.local_server.retry")}
      </button>
    </div>
  );
}
