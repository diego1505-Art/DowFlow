import { useEffect, useState } from "react";
import { useTranslation } from "@/languages";
import type { LocalServerStatus as Status } from "../../electron/local-server";

const INITIAL: Status = {
  state: "starting",
  origin: "http://127.0.0.1:8765",
  owned: false,
  pid: null,
  restarts: 0,
};

export default function LocalServerStatus() {
  const { t } = useTranslation();
  const [status, setStatus] = useState<Status>(INITIAL);
  const [retrying, setRetrying] = useState(false);
  const bridge = window.linerElectron;

  useEffect(() => {
    if (!bridge?.localServerStatus) return;
    let mounted = true;
    void bridge.localServerStatus().then((next) => {
      if (mounted) setStatus(next);
    });
    const unsubscribe = bridge.onLocalServerStatus?.((next) => {
      if (mounted) setStatus(next);
    });
    return () => {
      mounted = false;
      unsubscribe?.();
    };
  }, [bridge]);

  if (!bridge?.localServerStatus) return null;

  const retry = async () => {
    if (!bridge.retryLocalServer || retrying) return;
    setRetrying(true);
    try {
      setStatus(await bridge.retryLocalServer());
    } finally {
      setRetrying(false);
    }
  };

  const state = status.state;
  const label =
    state === "ready"
      ? status.owned
        ? t("common.local_server.ready")
        : t("common.local_server.ready_external")
      : state === "error"
        ? t("common.local_server.error")
        : state === "stopped"
          ? t("common.local_server.stopped")
          : t("common.local_server.starting");
  const dot =
    state === "ready"
      ? "bg-emerald-400"
      : state === "error"
        ? "bg-rose-400"
        : state === "stopped"
          ? "bg-white/35"
          : "bg-amber-300 animate-pulse";

  return (
    <div
      role="status"
      aria-live="polite"
      title={status.message || label}
      className="fixed bottom-3 left-3 z-[140] flex max-w-[min(420px,calc(100vw-24px))] items-center gap-2 rounded-full border border-white/10 bg-black/55 px-2.5 py-1.5 text-[11px] font-[600] text-white/80 backdrop-blur-md"
    >
      <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${dot}`} />
      <span className="truncate">{label}</span>
      {state === "error" && (
        <button
          type="button"
          onClick={() => void retry()}
          disabled={retrying}
          className="shrink-0 cursor-pointer rounded-full border border-white/20 bg-transparent px-2 py-0.5 text-[10.5px] text-white/90 hover:bg-white/10 disabled:cursor-wait disabled:opacity-60"
        >
          {retrying ? "…" : t("common.local_server.retry")}
        </button>
      )}
    </div>
  );
}
