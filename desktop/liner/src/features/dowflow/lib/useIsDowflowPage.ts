import { useLocation } from "react-router-dom";

/** True on the embedded DowFlow route, where the menu owns the whole canvas. */
export function useIsDowflowPage(): boolean {
  const { pathname } = useLocation();
  return pathname === "/dowflow";
}
