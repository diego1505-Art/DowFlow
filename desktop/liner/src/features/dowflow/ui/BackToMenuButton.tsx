import { Link } from "react-router-dom";
import { LeftLine } from "@mingcute/react";
import { useTranslation } from "@/languages";

export function BackToMenuButton() {
  const { t } = useTranslation();

  return (
    <Link
      to="/dowflow"
      className="inline-flex items-center gap-[6px] rounded-full border border-border-primary/40 bg-bg-panel/60 px-[10px] py-[5px] text-[11px] font-[600] text-text-primary backdrop-blur-md transition-colors hover:bg-border-alpha-14"
    >
      <LeftLine size={14} />
      {t("common.dowflow.back_to_menu")}
    </Link>
  );
}

export default BackToMenuButton;
