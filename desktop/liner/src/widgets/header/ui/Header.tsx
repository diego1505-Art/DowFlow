import { forwardRef, memo } from "react";
import { motion } from "framer-motion";
import WindowControls, {
  WINDOW_CONTROLS_LAYOUT_ID,
  WINDOW_CONTROLS_MORPH,
} from "@/features/navigation/ui/WindowControls";
import { QuitMusicButton } from "@/features/navigation/ui/QuitMusicButton";
import { cn } from "@/shared/lib";
import { HEADER_HEIGHT } from "@/shared/lib/layout";
import { HistoryNavIsland } from "./HistoryNavIsland";

export interface HeaderProps {
  searchOpen?: boolean;
  onSearchToggle?: () => void;
  className?: string;
}

export const Header = forwardRef<HTMLElement, HeaderProps>(function Header(
  { className },
  ref,
) {
  return (
    <header
      ref={ref}
      data-testid="liner-header"
      data-window-drag
      style={{ height: HEADER_HEIGHT }}
      className={cn(
        "relative z-45 w-full shrink-0 select-none bg-transparent flex items-center justify-end",
        className,
      )}
    >
      <div
        data-no-window-drag
        className="flex items-center gap-[8px] ml-[6px] mr-auto shrink-0"
      >
        <QuitMusicButton />
      </div>
      <div className="flex items-center gap-[8px] mr-[6px] shrink-0">
        <HistoryNavIsland />
        <motion.div
          layoutId={WINDOW_CONTROLS_LAYOUT_ID}
          transition={WINDOW_CONTROLS_MORPH}
          data-no-window-drag
          data-no-tooltip="true"
          className="h-[38px] flex items-center gap-[2px] px-[4px] rounded-[10px] shrink-0 bg-bg-glass backdrop-blur-[20px]"
        >
          <WindowControls bare />
        </motion.div>
      </div>
    </header>
  );
});

export default memo(Header);
