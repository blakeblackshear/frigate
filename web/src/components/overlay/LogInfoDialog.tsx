import { LogLine } from "@/types/log";
import { isDesktop } from "react-device-detect";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "../ui/sheet";
import {
  Drawer,
  DrawerContent,
  DrawerDescription,
  DrawerHeader,
  DrawerTitle,
} from "../ui/drawer";
import { LogChip } from "../indicators/Chip";
import { useMemo } from "react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { useDocDomain } from "@/hooks/use-doc-domain";

type LogInfoDialogProps = {
  logLine?: LogLine;
  setLogLine: (log: LogLine | undefined) => void;
};
export default function LogInfoDialog({
  logLine,
  setLogLine,
}: LogInfoDialogProps) {
  const { t } = useTranslation(["views/system"]);
  const Overlay = isDesktop ? Sheet : Drawer;
  const Content = isDesktop ? SheetContent : DrawerContent;
  const Header = isDesktop ? SheetHeader : DrawerHeader;
  const Title = isDesktop ? SheetTitle : DrawerTitle;
  const Description = isDesktop ? SheetDescription : DrawerDescription;

  const helpfulLinks = useHelpfulLinks(logLine?.content);

  return (
    <Overlay
      open={logLine != undefined}
      onOpenChange={(open) => {
        if (!open) {
          setLogLine(undefined);
        }
      }}
    >
      <Content
        className={isDesktop ? "" : "max-h-[75dvh] overflow-hidden p-2 pb-4"}
      >
        <Header className="sr-only">
          <Title>{t("logs.details.title", "Log Details")}</Title>
          <Description>
            {t(
              "logs.details.description",
              "View the severity, timestamp, source, and message for this log entry.",
            )}
          </Description>
        </Header>
        {logLine && (
          <div className="flex size-full flex-col gap-5">
            <div className="flex w-min flex-col gap-1.5">
              <div className="text-sm text-primary/40">
                {t("logs.type.label")}
              </div>
              <LogChip severity={logLine.severity} />
            </div>
            <div className="flex flex-col gap-1.5">
              <div className="text-sm text-primary/40">
                {t("logs.type.timestamp")}
              </div>
              <div className="text-sm">{logLine.dateStamp}</div>
            </div>
            <div className="flex flex-col gap-1.5">
              <div className="text-sm text-primary/40">
                {t("logs.type.tag")}
              </div>
              <div className="text-sm">{logLine.section}</div>
            </div>
            <div className="flex flex-col gap-1.5">
              <div className="text-sm text-primary/40">
                {t("logs.type.message")}
              </div>
              <div className="text-sm">
                {logLine.content.split("\n").map((line) => (
                  <>
                    {line}
                    <br />
                  </>
                ))}
              </div>
            </div>
            {helpfulLinks.length > 0 && (
              <div className="flex flex-col gap-1.5">
                <div className="text-sm text-primary/40">
                  {t("logs.details.helpfulLinks", "Helpful Links")}
                </div>
                {helpfulLinks.map((tip) => (
                  <Link to={tip.link} target="_blank" rel="noopener noreferrer">
                    <div className="text-sm text-selected hover:underline">
                      {tip.text}
                    </div>
                  </Link>
                ))}
              </div>
            )}
          </div>
        )}
      </Content>
    </Overlay>
  );
}

function useHelpfulLinks(content: string | undefined) {
  const { t } = useTranslation(["views/system"]);
  const { getLocaleDocUrl } = useDocDomain();
  return useMemo(() => {
    if (!content) {
      return [];
    }

    const links = [];
    if (/Could not clear [\d.]* currently [\d.]*/.exec(content)) {
      links.push({
        link: getLocaleDocUrl(
          "configuration/record#will-frigate-delete-old-recordings-if-my-storage-runs-out",
        ),
        text: t(
          "logs.details.storageCleanup",
          "Frigate Automatic Storage Cleanup",
        ),
      });
    }

    if (/Did not detect hwaccel/.exec(content)) {
      links.push({
        link: getLocaleDocUrl("configuration/hardware_acceleration_video"),
        text: t("logs.details.hwaccelSetup", "Set Up Hardware Acceleration"),
      });
    }

    if (
      content.includes(
        "/usr/lib/x86_64-linux-gnu/dri/iHD_drv_video.so init failed",
      ) ||
      content.includes(
        "/usr/lib/x86_64-linux-gnu/dri/i965_drv_video.so init failed",
      ) ||
      content.includes(
        "/usr/lib/x86_64-linux-gnu/dri/i965_drv_video.so init failed",
      ) ||
      content.includes("No VA display found for device /dev/dri/renderD128")
    ) {
      links.push({
        link: getLocaleDocUrl("configuration/hardware_acceleration_video"),
        text: t(
          "logs.details.hwaccelVerify",
          "Verify Hardware Acceleration Setup",
        ),
      });
    }

    if (content.includes("No EdgeTPU was detected")) {
      links.push({
        link: getLocaleDocUrl("troubleshooting/edgetpu"),
        text: t("logs.details.coralHelp", "Troubleshoot Coral"),
      });
    }

    if (content.includes("The current SHM size of")) {
      links.push({
        link: getLocaleDocUrl(
          "frigate/installation/#calculating-required-shm-size",
        ),
        text: t("logs.details.shmSize", "Calculate Correct SHM Size"),
      });
    }

    return links;
  }, [content, getLocaleDocUrl, t]);
}
