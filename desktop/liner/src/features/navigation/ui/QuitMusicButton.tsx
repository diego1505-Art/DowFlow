import logo from "@/assets/logo.svg";
import { useTranslation } from "@/languages";
import { useWindowAnimationStore } from "@/shared/ui";

/**
 * Music is its own desktop window. The DowFlow mark at the top of the sidebar
 * closes it and returns to the DowFlow menu, like the Stremio menu tab.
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
      className="flex items-center justify-center bg-transparent border-0 p-0 cursor-pointer active:scale-95 transition-transform duration-100"
    >
      <img
        src={logo}
        alt="DowFlow Music"
        width={30}
        height={23}
        className="h-[23px] w-auto object-contain select-none"
        draggable={false}
      />
    </button>
  );
}

export default QuitMusicButton;
