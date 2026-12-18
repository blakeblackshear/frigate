import { baseUrl } from "@/api/baseUrl";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { ReviewSegment } from "@/types/review";
import axios from "axios";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

const PADDING_SECONDS = 5;

function clipUrl(event: ReviewSegment) {
  const start = event.start_time - PADDING_SECONDS;
  const end =
    event.end_time == null
      ? Date.now() / 1000
      : event.end_time + PADDING_SECONDS;
  return `${baseUrl}api/${encodeURIComponent(event.camera)}/start/${start}/end/${end}/clip.mp4`;
}

type EventClipDialogProps = {
  event: ReviewSegment;
  onClose: () => void;
  onViewed: () => void;
};

export default function EventClipDialog({
  event,
  onClose,
  onViewed,
}: EventClipDialogProps) {
  const { t } = useTranslation(["components/player", "common"]);
  const [failed, setFailed] = useState(false);
  // Keep the playback range stable when the dashboard refreshes.
  const [src, setSrc] = useState(() => clipUrl(event));
  const viewed = useRef(false);

  useEffect(() => {
    function closeOnRightClick(e: MouseEvent) {
      if (e.button !== 2) return;
      e.preventDefault();
      e.stopPropagation();
      onClose();
    }

    document.addEventListener("contextmenu", closeOnRightClick, true);
    return () =>
      document.removeEventListener("contextmenu", closeOnRightClick, true);
  }, [onClose]);

  async function markViewed() {
    if (viewed.current || event.end_time == null) return;
    viewed.current = true;
    try {
      await axios.post("reviews/viewed", { ids: [event.id] });
      onViewed();
    } catch {
      viewed.current = false;
    }
  }

  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <DialogContent
        aria-describedby={undefined}
        className="w-[95vw] max-w-5xl gap-2 p-3"
      >
        <DialogTitle className="truncate pr-10 text-base">
          {event.camera} · {new Date(event.start_time * 1000).toLocaleString()}
        </DialogTitle>
        {failed ? (
          <div className="flex flex-col items-center gap-4 py-10">
            <p role="alert">{t("noRecordingsFoundForThisTime")}</p>
            <Button
              onClick={() => {
                setSrc(clipUrl(event));
                setFailed(false);
              }}
            >
              {t("button.retry", { ns: "common" })}
            </Button>
          </div>
        ) : (
          <video
            className="max-h-[78dvh] w-full bg-black"
            src={src}
            autoPlay
            muted
            playsInline
            controls
            controlsList="nodownload"
            onPlaying={markViewed}
            onError={() => setFailed(true)}
          />
        )}
      </DialogContent>
    </Dialog>
  );
}
