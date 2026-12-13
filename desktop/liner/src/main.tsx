import React from "react";
import ReactDOM from "react-dom/client";
import { initGlobalErrorHandlers } from "@/shared/utils/globalErrorHandlers";
import { hydrateScreenCache } from "@/shared/cache/screenCache";
import { applyStoredTheme } from "@/shared/utils/storedTheme";

initGlobalErrorHandlers();

const isOverlay = window.location.hash.startsWith("#/overlay");

// Montserrat, Roboto Flex and Geist Mono only style the player, the home
// headings and a few accents. They used to be a render-blocking <link> in
// index.html: on a slow link the whole window waited seconds for Google Fonts.
// Loading the stylesheet after the first render keeps the shell instant; the
// bundled SF Pro / Inter stack is the fallback until the fonts arrive.
const DISPLAY_FONTS_HREF =
  "https://fonts.googleapis.com/css2?family=Geist+Mono:wght@100..900&family=Montserrat:wght@100..900&family=Roboto+Flex:GRAD,XOPQ,XTRA,YOPQ,YTAS,YTDE,YTFI,YTLC,YTUC,opsz,wdth,wght@-200..150,27..175,323..603,25..135,649..854,-305..-98,560..788,416..570,528..760,8..144,25..151,100..1000&display=swap";

function loadDisplayFonts(): void {
  if (document.querySelector("link[data-liner-display-fonts]")) return;
  const link = document.createElement("link");
  link.rel = "stylesheet";
  link.href = DISPLAY_FONTS_HREF;
  link.dataset.linerDisplayFonts = "true";
  document.head.append(link);
}

if (!isOverlay) applyStoredTheme();

async function loadRoot(): Promise<React.ReactElement> {
  if (isOverlay) {
    const { default: OverlayApp } = await import("./app/OverlayApp");
    return <OverlayApp />;
  }
  const [
    { initMainWindowServices },
    { default: App },
    { default: RootErrorBoundary },
  ] = await Promise.all([
    import("./app/mainWindowServices"),
    import("./app/App"),
    import("@/shared/ui/RootErrorBoundary"),
    hydrateScreenCache(),
  ]);
  initMainWindowServices();
  return (
    <RootErrorBoundary>
      <App />
    </RootErrorBoundary>
  );
}

const rootElement = document.getElementById("root");

if (rootElement) {
  void loadRoot().then((root) => {
    ReactDOM.createRoot(rootElement).render(
      <React.StrictMode>{root}</React.StrictMode>,
    );
    if (!isOverlay) loadDisplayFonts();
  });
}
