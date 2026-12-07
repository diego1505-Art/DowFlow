import { LeftLine } from "@mingcute/react";
import { useTranslation } from "@/languages";
import { useWindowAnimationStore } from "@/shared/ui";

/**
 * Music is its own desktop window. Closing it is the way back to the DowFlow
 * menu that opened it: no embedded DowFlow page and no second window.
 */
export function QuitMusicButton() {
  const { t } = useTranslation();
  const label = t("common.dowflow.back_to_menu");
  const closeMusic = () => {
    if (window.linerElectron?.close) {
      useWindowAnimationStore.getState().triggerClose();
      return;
    }

    // Browser preview has no desktop bridge; close the popup directly.
    window.close();
  };

  return (
    <button
      type="button"
      data-testid="quit-music"
      aria-label={label}
      title={label}
      onClick={closeMusic}
      className="inline-flex cursor-pointer items-center gap-[6px] rounded-full border border-border-primary/40 bg-bg-panel/60 px-[10px] py-[5px] text-[11px] font-[600] text-text-primary backdrop-blur-md transition-colors hover:bg-border-alpha-14 active:scale-[0.98]"
    >
      <LeftLine size={14} />
      {label}
    </button>
  );
}

export default QuitMusicButton;
