"""Notice kinds and the definitions that fix their severity and category."""

from dataclasses import dataclass
from enum import Enum
from typing import Any


class NoticeSeverity(str, Enum):
    critical = "critical"
    error = "error"
    warning = "warning"
    info = "info"


SEVERITY_ORDER: dict[NoticeSeverity, int] = {
    NoticeSeverity.critical: 0,
    NoticeSeverity.error: 1,
    NoticeSeverity.warning: 2,
    NoticeSeverity.info: 3,
}


@dataclass(frozen=True)
class NoticeKind:
    """One kind of notice. Producers pass the key; everything else comes from here.

    Attributes:
        key: Stable machine-readable name, also the translation key suffix
        severity: critical when a part of the system is down, otherwise
            error, warning, or info
        category: camera, detector, model, or system; a camera scope is a
            camera name, and the UI shows it
        link: app route or absolute URL for the row, filled in from params
        counts_repeats: whether raising an existing notice counts another
            occurrence, which also shows an acknowledged notice again
        batch_repeats: whether repeats wait in memory for the next flush
        keep_latest: rows of this kind to keep; a new row drops the oldest
        keeps_mute: whether a mute outlives the notice, so a muted notice stays
            hidden when it happens again; it stays in the hidden list until shown
        reportable: whether a future analytics reporter may send this kind's counts
    """

    key: str
    severity: NoticeSeverity
    category: str
    link: str | None = None
    counts_repeats: bool = True
    batch_repeats: bool = False
    keep_latest: int | None = None
    keeps_mute: bool = False
    reportable: bool = True

    def link_for(self, params: dict[str, Any]) -> str | None:
        """The link with params filled in, or None if a param is missing."""
        if self.link is None:
            return None

        try:
            return self.link.format(**params)
        except (KeyError, IndexError, TypeError, ValueError):
            return None


_KINDS = (
    NoticeKind(
        "detector_stuck", NoticeSeverity.warning, "detector", link="/system#general"
    ),
    NoticeKind("model_download_failed", NoticeSeverity.error, "model"),
    # raised when the outage starts and resolved when the storage returns; a
    # mute lasts, so a drive that drops out now and then is not muted again
    NoticeKind(
        "recordings_unavailable",
        NoticeSeverity.critical,
        "system",
        link="/system#storage",
        keeps_mute=True,
    ),
    NoticeKind(
        "skipped_detections",
        NoticeSeverity.warning,
        "camera",
        link="/system#cameras",
    ),
    NoticeKind(
        "ffmpeg_high_cpu", NoticeSeverity.warning, "camera", link="/system#cameras"
    ),
    NoticeKind(
        "detect_high_cpu", NoticeSeverity.warning, "camera", link="/system#cameras"
    ),
    # once per run of recordings with almost no audio, which stall in browsers
    NoticeKind(
        "recording_audio_dropout",
        NoticeSeverity.warning,
        "camera",
        link="/settings?page=cameraFfmpeg&camera={camera}",
    ),
    NoticeKind("shm_too_low", NoticeSeverity.warning, "system", link="/system#storage"),
    NoticeKind(
        "object_processing_behind",
        NoticeSeverity.warning,
        "system",
        link="/system#cameras",
    ),
    # scoped to one of the main process's threads, which only a restart brings back
    NoticeKind("thread_crashed", NoticeSeverity.error, "system", link="/logs"),
    # one row per user per burst; the login log lines carry the address
    NoticeKind(
        "failed_login",
        NoticeSeverity.warning,
        "system",
        link="/logs",
        batch_repeats=True,
        keep_latest=100,
    ),
    # one row per release, so muting it lasts until the next release
    NoticeKind(
        "update_available",
        NoticeSeverity.info,
        "system",
        link="https://github.com/blakeblackshear/frigate/releases/tag/v{version}",
        counts_repeats=False,
        keep_latest=1,
        reportable=False,
    ),
    # raised while analytics is off; the row keeps a dismissal across restarts
    NoticeKind(
        "analytics_prompt",
        NoticeSeverity.info,
        "system",
        link="/settings?page=systemTelemetry",
        counts_repeats=False,
        reportable=False,
    ),
)

NOTICE_KINDS: dict[str, NoticeKind] = {kind.key: kind for kind in _KINDS}

# the Health tab builds config and stream check rows in the browser, so a notice
# row of these kinds only records a mute; its other fields are placeholders
CHECK_KINDS = frozenset({"config", "stream"})


def notice_id(kind: str, scope: str | None) -> str:
    """The row id for a kind and optional scope."""
    return f"{kind}:{scope}" if scope else kind
