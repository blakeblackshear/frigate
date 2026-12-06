import { useTranslation } from "react-i18next";
import { cn } from "@/lib/utils";
import { AiOutlineLoading3Quarters } from "react-icons/ai";

export default function ActivityIndicator({ className = "w-full", size = 30 }) {
  const { t } = useTranslation(["common"]);
  return (
    <div
      className={cn("flex items-center justify-center", className)}
      aria-label={t("label.loading", "Loading…")}
    >
      <AiOutlineLoading3Quarters className="animate-spin" size={size} />
    </div>
  );
}
