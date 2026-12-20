import { baseUrl } from "@/api/baseUrl";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { ReviewSegment } from "@/types/review";
import Hls from "hls.js";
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
  return `${baseUrl}vod/${encodeURIComponent(event.camera)}/start/${start}/end/${end}/master.m3u8`;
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
  const { t } = useTranslation(["components/player", "common", "views/events"]);
  const [failed, setFailed] = useState(false);
  // Keep the playback range stable when the dashboard refreshes.
  const [src, setSrc] = useState(() => clipUrl(event));
  const [video, setVideo] = useState<HTMLVideoElement | null>(null);
  const [saving, setSaving] = useState(false);
  const [saveFailed, setSaveFailed] = useState(false);
  const markButton = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!video || failed) return;
    if (video.canPlayType("application/vnd.apple.mpegurl")) {
      video.src = src;
      return;
    }
    if (!Hls.isSupported()) {
      setFailed(true);
      return;
    }
    const hls = new Hls();
    hls.on(Hls.Events.ERROR, (_, data) => {
      if (data.fatal) setFailed(true);
    });
    hls.loadSource(src);
    hls.attachMedia(video);
    return () => hls.destroy();
  }, [video, src, failed]);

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
    setSaving(true);
    try {
      await axios.post("reviews/viewed", { ids: [event.id] });
      onViewed();
      if (markButton.current) onClose();
    } catch {
      setSaving(false);
      setSaveFailed(true);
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
        className="h-[94dvh] w-[96vw] max-w-none grid-rows-[auto_minmax(0,1fr)] gap-2 p-3"
      >
        <div className="flex flex-wrap items-center justify-between gap-2 pr-10">
          <DialogTitle className="truncate text-base">
            {event.camera} ·{" "}
            {new Date(event.start_time * 1000).toLocaleString()}
          </DialogTitle>
          <Button
            ref={markButton}
            size="sm"
            disabled={saving}
            onClick={markViewed}
          >
            {saveFailed && (
              <span role="alert">{t("button.retry", { ns: "common" })} · </span>
            )}
            {t("markAsReviewed", { ns: "views/events" })}
          </Button>
        </div>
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
            ref={setVideo}
            className="size-full min-h-0 bg-black object-contain"
            autoPlay
            muted
            playsInline
            controls
            controlsList="nodownload"
            onError={() => setFailed(true)}
          />
        )}
      </DialogContent>
    </Dialog>
  );
}
