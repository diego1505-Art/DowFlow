import { useEffect } from "react";
import { useNavigate } from "react-router-dom";
import type { DeeplinkTarget } from "../../electron/deeplink";
import { api, toClientTrack } from "@/shared/api";
import { playerEngine } from "@/features/player";

// opens shared entities arriving via liner:// deeplinks (main pre-validates)
export default function DeeplinkHandler() {
  const navigate = useNavigate();

  useEffect(() => {
    const off = window.linerElectron?.onDeeplink((target: DeeplinkTarget) => {
      void (async () => {
        try {
          switch (target.type) {
            case "home":
              navigate("/");
              break;
            case "artist":
              navigate(`/artist?id=${encodeURIComponent(target.id)}`);
              break;
            case "album":
              navigate(
                `/collection?type=album&id=${encodeURIComponent(target.id)}`,
              );
              break;
            case "playlist":
              navigate(
                `/collection?type=playlist&id=${encodeURIComponent(target.id)}`,
              );
              break;
            case "track": {
              const track = toClientTrack(await api.getTrack(target.id));
              playerEngine.playTrack(
                track,
                [track],
                track.artists,
                track.coverUrl,
              );
              navigate("/player");
              break;
            }
          }
        } catch {
          // unknown id or offline, stay where we are
        }
      })();
    });
    return off;
  }, [navigate]);

  return null;
}
