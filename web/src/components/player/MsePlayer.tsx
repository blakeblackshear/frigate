import { baseUrl } from "@/api/baseUrl";
import { useUserPersistence } from "@/hooks/use-user-persistence";
import {
  LivePlayerError,
  PlayerStatsType,
  VideoResolutionType,
} from "@/types/live";
import {
  CSSProperties,
  SetStateAction,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { isIOS, isSafari } from "react-device-detect";

const CONNECT_TIMEOUT_MS = 5000;
const FIRST_FRAME_TIMEOUT_MS = 8000;
const RETRY_DELAYS_MS = [500, 1000, 2000];
const GRID_RETRY_DELAYS_MS = [...RETRY_DELAYS_MS, 5000];

function presentedFrames(video: HTMLVideoElement) {
  const quality = video.getVideoPlaybackQuality?.();
  return quality?.totalVideoFrames
    ? quality.totalVideoFrames - quality.droppedVideoFrames
    : undefined;
}

const CODECS: string[] = [
  "avc1.640029", // H.264 high 4.1 (Chromecast 1st and 2nd Gen)
  "avc1.64002A", // H.264 high 4.2 (Chromecast 3rd Gen)
  "avc1.640033", // H.264 high 5.1 (Chromecast with Google TV)
  "hvc1.1.6.L153.B0", // H.265 main 5.1 (Chromecast Ultra)
  "mp4a.40.2", // AAC LC
  "mp4a.40.5", // AAC HE
  "flac", // FLAC (PCM compatible)
  "opus", // OPUS Chrome, Firefox
];

type MSEPlayerProps = {
  camera: string;
  className?: string;
  playbackEnabled?: boolean;
  audioEnabled?: boolean;
  volume?: number;
  playInBackground?: boolean;
  pip?: boolean;
  getStats?: boolean;
  setStats?: (stats: PlayerStatsType) => void;
  onPlaying?: () => void;
  setFullResolution?: React.Dispatch<SetStateAction<VideoResolutionType>>;
  gridRecovery?: { cameraName: string; onRetry: () => void };
  onRetryExhausted?: () => void;
  onError?: (error: LivePlayerError) => void;
};

function MSEPlayer({
  camera,
  className,
  playbackEnabled = true,
  audioEnabled = false,
  volume,
  playInBackground = false,
  pip = false,
  getStats = false,
  setStats,
  onPlaying,
  setFullResolution,
  onError,
  gridRecovery,
  onRetryExhausted,
}: MSEPlayerProps) {
  const isGrid = !!gridRecovery;
  const BUFFERING_COOLDOWN_TIMEOUT: number = 5000;

  const visibilityCheck: boolean = !pip;
  const [isPlaying, setIsPlaying] = useState(false);
  const lastJumpTimeRef = useRef(0);

  const MAX_BUFFER_ENTRIES = 10; // Size of the rolling window  of buffered times
  const bufferTimes = useRef<number[]>([]);
  const bufferIndex = useRef(0);

  const stallTimer = useRef<number | undefined>(undefined);
  const startupTimer = useRef<number | undefined>(undefined);
  const retryTimer = useRef<number | undefined>(undefined);
  const listeners = useRef<AbortController | null>(null);
  const totalBytesLoaded = useRef(0);

  const [fallbackTimeout] = useUserPersistence<number>(
    "liveFallbackTimeout",
    3,
  );

  const videoRef = useRef<HTMLVideoElement>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const ondataRef = useRef<((data: ArrayBufferLike) => void) | null>(null);
  const onmessageRef = useRef<{
    [key: string]: (msg: { value: string; type: string }) => void;
  }>({});
  const msRef = useRef<MediaSource | null>(null);
  const mseCodecRef = useRef<string | null>(null);
  const wsURL = useMemo(() => {
    return `${baseUrl.replace(/^http/, "ws")}live/mse/api/ws?src=${camera}`;
  }, [camera]);

  const handleError = useCallback(
    (error: LivePlayerError, description: string = "Unknown error") => {
      // eslint-disable-next-line no-console
      console.error(
        `${camera} - MSE error '${error}': ${description} See the documentation: https://docs.frigate.video/configuration/live/#live-player-error-messages`,
      );

      if (mseCodecRef.current) {
        // eslint-disable-next-line no-console
        console.error(
          `${camera} - Browser negotiated codecs: ${mseCodecRef.current}`,
        );
        // eslint-disable-next-line no-console
        console.error(`${camera} - Supported codecs: ${CODECS.join(", ")}`);
      }
      onError?.(error);
    },
    [camera, onError],
  );

  const handleLoadedMetadata = useCallback(() => {
    if (videoRef.current && setFullResolution) {
      setFullResolution({
        width: videoRef.current.videoWidth,
        height: videoRef.current.videoHeight,
      });
    }
  }, [setFullResolution]);

  const play = () => {
    const currentVideo = videoRef.current;

    if (currentVideo) {
      currentVideo.play().catch((er: { name: string }) => {
        if (er.name === "NotAllowedError" && !currentVideo.muted) {
          currentVideo.muted = true;
          currentVideo.play().catch(() => {});
        }
      });
    }
  };

  const codecs = useCallback((isSupported: (type: string) => boolean) => {
    return CODECS.filter((codec) =>
      isSupported(`video/mp4; codecs="${codec}"`),
    ).join();
  }, []);

  const onDisconnect = useCallback((video = videoRef.current) => {
    // Invalidate the owner before close/load can dispatch any more events.
    const ws = wsRef.current;
    wsRef.current = null;
    listeners.current?.abort();
    listeners.current = null;
    window.clearTimeout(startupTimer.current);
    window.clearTimeout(retryTimer.current);
    window.clearTimeout(stallTimer.current);
    ws?.close();

    bufferTimes.current = [];
    bufferIndex.current = 0;
    setIsPlaying(false);

    // Release the decoder before another connection claims its resources.
    if (video) {
      video.pause();

      if (video.src.startsWith("blob:")) {
        URL.revokeObjectURL(video.src);
      }

      video.removeAttribute("src");
      video.srcObject = null;
      video.load();
    }

    msRef.current = null;
    mseCodecRef.current = null;
    ondataRef.current = null;
    onmessageRef.current = {};
  }, []);

  const handlePause = useCallback(() => {
    // don't let the user pause the live stream
    if (isPlaying && playbackEnabled) {
      videoRef.current?.play();
    }
  }, [isPlaying, playbackEnabled]);

  const onOpen = (
    ws: WebSocket,
    signal: AbortSignal,
    retry: (reason: string) => void,
  ) => {
    ws.addEventListener(
      "message",
      (ev) => {
        if (wsRef.current !== ws) return;
        if (typeof ev.data === "string") {
          const msg = JSON.parse(ev.data);
          for (const mode in onmessageRef.current) {
            onmessageRef.current[mode](msg);
          }
        } else {
          ondataRef.current?.(ev.data);
        }
      },
      { signal },
    );

    ondataRef.current = null;
    onmessageRef.current = {};

    // Create a fresh MediaSource for this connection to avoid stale sourceopen events
    // from previous connections interfering with this one
    const MediaSourceConstructor =
      "ManagedMediaSource" in window ? window.ManagedMediaSource : MediaSource;
    // @ts-expect-error for typing
    msRef.current = new MediaSourceConstructor();

    onMse(ws, signal, retry);
  };

  const onMse = (
    ws: WebSocket,
    signal: AbortSignal,
    retry: (reason: string) => void,
  ) => {
    const source = msRef.current;
    const video = videoRef.current;
    if (!source || !video) return;
    const managed = "ManagedMediaSource" in window;
    const MediaSourceType = source.constructor as typeof MediaSource;
    let negotiationTimer: number | undefined;
    signal.addEventListener("abort", () =>
      window.clearTimeout(negotiationTimer),
    );
    source.addEventListener(
      "sourceopen",
      () => {
        if (wsRef.current !== ws) return;
        if (!managed) URL.revokeObjectURL(video.src);
        negotiationTimer = window.setTimeout(
          () => retry("MSE negotiation timed out"),
          (fallbackTimeout ?? 3) * 1000,
        );
        ws.send(
          JSON.stringify({
            type: "mse",
            value: codecs(MediaSourceType.isTypeSupported),
          }),
        );
      },
      { once: true, signal },
    );
    if (managed) {
      video.disableRemotePlayback = true;
      video.srcObject = source;
    } else {
      video.src = URL.createObjectURL(source);
      video.srcObject = null;
    }
    play();

    onmessageRef.current["mse"] = (msg) => {
      if (msg.type !== "mse") return;
      window.clearTimeout(negotiationTimer);

      // Store the codec value for error logging
      mseCodecRef.current = msg.value;

      let sb: SourceBuffer | undefined;
      try {
        sb = msRef.current?.addSourceBuffer(msg.value);
        if (sb?.mode) {
          sb.mode = "segments";
        }
      } catch (e) {
        // Safari sometimes throws this error
        if (
          !isGrid &&
          e instanceof DOMException &&
          e.name === "InvalidStateError"
        ) {
          if (wsRef.current) {
            onDisconnect();
          }
          handleError("mse-decode", "Safari reported InvalidStateError.");
          return;
        } else {
          retry("Cannot create MSE source buffer");
          return;
        }
      }

      sb?.addEventListener("updateend", () => {
        if (wsRef.current !== ws || sb.updating) return;

        try {
          if (bufLen > 0) {
            const data = buf.slice(0, bufLen);
            bufLen = 0;
            sb.appendBuffer(data);
          } else if (sb.buffered && sb.buffered.length) {
            const end = sb.buffered.end(sb.buffered.length - 1) - 10;
            const start = sb.buffered.start(0);
            if (end - start > 1) {
              sb.remove(start, end);
              msRef.current?.setLiveSeekableRange(end, end + 10);
            }
          }
        } catch (e) {
          // no-op
        }
      });

      const buf = new Uint8Array(2 * 1024 * 1024);
      let bufLen = 0;

      ondataRef.current = (data) => {
        totalBytesLoaded.current += data.byteLength;

        if (sb?.updating || bufLen > 0) {
          const b = new Uint8Array(data);
          if (bufLen + b.byteLength > buf.length) {
            retry("MSE append queue overflow");
            return;
          }
          buf.set(b, bufLen);
          bufLen += b.byteLength;
          // console.debug("VideoRTC.buffer", b.byteLength, bufLen);
        } else {
          try {
            sb?.appendBuffer(data as ArrayBuffer);
          } catch (e) {
            // no-op
          }
        }
      };
    };
  };

  const getBufferedTime = (video: HTMLVideoElement | null) => {
    if (!video || video.buffered.length === 0) return 0;
    return video.buffered.end(video.buffered.length - 1) - video.currentTime;
  };

  const jumpToLive = () => {
    if (!videoRef.current) return;

    const buffered = videoRef.current.buffered;
    if (buffered.length > 0) {
      const liveEdge = buffered.end(buffered.length - 1);
      // Jump to the live edge
      videoRef.current.currentTime = liveEdge - 0.45;
      lastJumpTimeRef.current = Date.now();
    }
  };

  const calculateAdaptiveBufferThreshold = () => {
    const filledEntries = bufferTimes.current.length;
    const sum = bufferTimes.current.reduce((a, b) => a + b, 0);
    const averageBufferTime = filledEntries ? sum / filledEntries : 0;
    return averageBufferTime * (isSafari || isIOS ? 3 : 0.6);
  };

  const calculateAdaptivePlaybackRate = (
    bufferTime: number,
    bufferThreshold: number,
  ) => {
    const alpha = 0.1; // aggressiveness of playback rate increase
    const beta = 0.3; // steepness of exponential growth

    // don't adjust playback rate if we're close enough to live
    // or if we just started streaming
    if (
      ((bufferTime <= bufferThreshold && bufferThreshold < 1) ||
        bufferTime < 1) &&
      bufferTimes.current.length <= MAX_BUFFER_ENTRIES
    ) {
      return 1;
    }
    const rate = 1 + alpha * Math.exp(beta * bufferTime - bufferThreshold);
    return Math.min(rate, 2);
  };

  const onProgress = useCallback(() => {
    const ws = wsRef.current;
    if (!ws || !isPlaying) return;
    const bufferTime = getBufferedTime(videoRef.current);

    if (
      videoRef.current &&
      (videoRef.current.playbackRate === 1 || bufferTime < 1)
    ) {
      if (bufferTimes.current.length < MAX_BUFFER_ENTRIES) {
        bufferTimes.current.push(bufferTime);
      } else {
        bufferTimes.current[bufferIndex.current] = bufferTime;
        bufferIndex.current = (bufferIndex.current + 1) % MAX_BUFFER_ENTRIES;
      }
    }

    const bufferThreshold = calculateAdaptiveBufferThreshold();

    // The grid checks buffer and frame progress independently of progress events.
    if (isGrid && bufferTime > 10) return;
    // if we have more than 10 seconds of buffer, something's wrong so error out
    if (
      !isGrid &&
      playbackEnabled &&
      (bufferThreshold > 10 || bufferTime > 10)
    ) {
      onDisconnect();
      handleError(
        "stalled",
        "Buffer time (10 seconds) exceeded, browser may not be playing media correctly.",
      );
      return;
    }

    const playbackRate = calculateAdaptivePlaybackRate(
      bufferTime,
      bufferThreshold,
    );

    // if we're above our rolling average threshold or have > 3 seconds of
    // buffered data and we're playing, we may have drifted from actual live
    // time
    if (videoRef.current && playbackEnabled) {
      if (
        bufferTime > 0.4 &&
        Date.now() - lastJumpTimeRef.current > BUFFERING_COOLDOWN_TIMEOUT
      ) {
        // Jump to live on Safari/iOS due to a change of playback rate causing re-buffering
        jumpToLive();
      } else {
        // increase/decrease playback rate to compensate - non Safari/iOS only
        if (videoRef.current.playbackRate !== playbackRate) {
          videoRef.current.playbackRate = playbackRate;
        }
      }
    }

    if (!isGrid && onError != undefined) {
      if (videoRef.current?.paused) {
        return;
      }

      window.clearTimeout(stallTimer.current);
      const timeoutDuration =
        bufferTime == 0
          ? (fallbackTimeout ?? 3) * 2 * 1000
          : (fallbackTimeout ?? 3) * 1000;
      stallTimer.current = window.setTimeout(() => {
        if (
          document.visibilityState === "visible" &&
          wsRef.current === ws &&
          videoRef.current
        ) {
          onDisconnect();
          handleError(
            "stalled",
            `Media playback has stalled after ${timeoutDuration / 1000} seconds due to insufficient buffering or a network interruption.`,
          );
        }
      }, timeoutDuration);
    }
  }, [
    isGrid,
    isPlaying,
    onDisconnect,
    onError,
    handleError,
    playbackEnabled,
    fallbackTimeout,
  ]);

  // Updating callbacks and saved preferences must not restart a healthy stream.
  const handlers = {
    gridRecovery,
    fallbackTimeout,
    onOpen,
    onPlaying,
    handleLoadedMetadata,
    handleError,
    onRetryExhausted,
  };
  const latest = useRef(handlers);
  useLayoutEffect(() => {
    latest.current = handlers;
  });

  useEffect(() => {
    const video = videoRef.current;
    if (!video || !playbackEnabled) return;
    let retries = 0;

    const monitorGridPlayback = (
      ws: WebSocket,
      signal: AbortSignal,
      retry: (reason: string) => void,
    ) => {
      const interval = Math.max(
        3000,
        (latest.current.fallbackTimeout ?? 3) * 1000,
      );
      let previousBytes = totalBytesLoaded.current;
      let previousTime = video.currentTime;
      let previousFrames = presentedFrames(video);
      let stalled = 0;
      let healthy = 0;
      const monitor = window.setInterval(() => {
        if (wsRef.current !== ws || document.hidden) return;
        const bytes = totalBytesLoaded.current;
        const frames = presentedFrames(video);
        const receiving = bytes !== previousBytes;
        const advancing = video.currentTime !== previousTime;
        const rendering = frames === undefined || frames !== previousFrames;
        previousBytes = bytes;
        previousTime = video.currentTime;
        previousFrames = frames;

        // Browsers may suppress painting behind the detail view.
        if (
          receiving &&
          (!advancing || !rendering) &&
          window.getComputedStyle(video).visibility === "hidden"
        ) {
          stalled = 0;
          return;
        }
        if (getBufferedTime(video) > 10) {
          retry("Playback buffer exceeded 10s");
        } else if (advancing && rendering) {
          stalled = 0;
          // One decoded frame is not enough to reset a flapping stream.
          if (++healthy >= 2) retries = 0;
        } else {
          healthy = 0;
          if (++stalled >= 2) {
            retry(
              !receiving
                ? "No incoming media or playback progress"
                : !advancing
                  ? "Media arriving but playback time stalled"
                  : "Playback advancing without new video frames",
            );
          }
        }
      }, interval);
      signal.addEventListener("abort", () => window.clearInterval(monitor));
    };

    const connect = () => {
      if (!video.isConnected || wsRef.current) return;
      window.clearTimeout(retryTimer.current);
      const ws = new WebSocket(wsURL);
      wsRef.current = ws;
      ws.binaryType = "arraybuffer";
      const controller = new AbortController();
      listeners.current = controller;
      const { signal } = controller;

      const retry = (reason: string) => {
        if (wsRef.current !== ws) return;
        const grid = latest.current.gridRecovery;
        if (grid) {
          const delay = GRID_RETRY_DELAYS_MS[retries] ?? 10000;
          retries++;
          // eslint-disable-next-line no-console
          console.warn(
            `[MSE] ${grid.cameraName} (${camera}): ${reason}; retry in ${delay}ms`,
            {
              readyState: video.readyState,
              bufferedSeconds: getBufferedTime(video),
              currentTime: video.currentTime,
              codec: mseCodecRef.current,
            },
          );
          onDisconnect();
          grid.onRetry();
          retryTimer.current = window.setTimeout(connect, delay);
          return;
        }
        onDisconnect();
        const delay = RETRY_DELAYS_MS[retries];
        // eslint-disable-next-line no-console
        console.debug(
          camera,
          reason,
          delay === undefined
            ? "MSE retries exhausted"
            : `MSE retry in ${delay}ms`,
        );
        if (delay === undefined) {
          if (latest.current.onRetryExhausted) {
            latest.current.onRetryExhausted();
          } else {
            latest.current.handleError("startup", reason);
            retryTimer.current = window.setTimeout(connect, 10000);
          }
          return;
        }
        retries++;
        retryTimer.current = window.setTimeout(connect, delay);
      };

      startupTimer.current = window.setTimeout(
        () => retry("WebSocket connection timed out"),
        CONNECT_TIMEOUT_MS,
      );
      ws.addEventListener(
        "close",
        (event) => retry(`WebSocket closed (${event.code})`),
        { signal },
      );
      ws.addEventListener("error", () => retry("WebSocket connection failed"), {
        signal,
      });
      ws.addEventListener(
        "open",
        () => {
          if (wsRef.current !== ws) return;
          window.clearTimeout(startupTimer.current);
          startupTimer.current = window.setTimeout(
            () => retry("No first frame"),
            FIRST_FRAME_TIMEOUT_MS,
          );
          video.addEventListener(
            "loadeddata",
            () => {
              if (
                wsRef.current !== ws ||
                video.readyState < HTMLMediaElement.HAVE_CURRENT_DATA
              )
                return;
              window.clearTimeout(startupTimer.current);
              if (isGrid) {
                monitorGridPlayback(ws, signal, retry);
              } else {
                retries = 0;
              }
              latest.current.handleLoadedMetadata();
              latest.current.onPlaying?.();
              setIsPlaying(true);
              lastJumpTimeRef.current = Date.now();
            },
            { signal, once: true },
          );
          latest.current.onOpen(ws, signal, retry);
        },
        { signal, once: true },
      );
      video.addEventListener(
        "error",
        () => {
          if (!video.error || wsRef.current !== ws) return;
          if (
            !isGrid &&
            video.error.code === MediaError.MEDIA_ERR_DECODE &&
            (isSafari || isIOS)
          ) {
            onDisconnect();
            latest.current.handleError(
              "mse-decode",
              "Safari reported decoding errors.",
            );
          } else {
            retry(`Media error ${video.error.code}`);
          }
        },
        { signal },
      );
    };

    const watchVisibility = visibilityCheck && !playInBackground;
    const syncVisibility = () => {
      if (watchVisibility && document.hidden) onDisconnect();
      else connect();
    };
    syncVisibility();
    if (watchVisibility)
      document.addEventListener("visibilitychange", syncVisibility);
    return () => {
      document.removeEventListener("visibilitychange", syncVisibility);
      onDisconnect(video);
    };
  }, [
    camera,
    wsURL,
    isGrid,
    playbackEnabled,
    visibilityCheck,
    playInBackground,
    onDisconnect,
  ]);

  // control pip

  useEffect(() => {
    if (!videoRef.current || !pip) {
      return;
    }

    videoRef.current.requestPictureInPicture();
  }, [pip, videoRef]);

  // control volume

  useEffect(() => {
    if (!videoRef.current || volume == undefined) {
      return;
    }

    videoRef.current.volume = volume;
  }, [volume, videoRef]);

  // stats

  useEffect(() => {
    const video = videoRef.current;
    let lastLoadedBytes = totalBytesLoaded.current;
    let lastTimestamp = Date.now();

    if (!getStats) return;

    const updateStats = () => {
      if (video) {
        const now = Date.now();
        const bytesLoaded = totalBytesLoaded.current;
        const timeElapsed = (now - lastTimestamp) / 1000; // seconds
        const bandwidth = (bytesLoaded - lastLoadedBytes) / timeElapsed / 1000; // kBps

        lastLoadedBytes = bytesLoaded;
        lastTimestamp = now;

        const latency =
          video.seekable.length > 0
            ? Math.max(
                0,
                video.seekable.end(video.seekable.length - 1) -
                  video.currentTime,
              )
            : 0;

        const videoQuality = video.getVideoPlaybackQuality();
        const { totalVideoFrames, droppedVideoFrames } = videoQuality;
        const droppedFrameRate = totalVideoFrames
          ? (droppedVideoFrames / totalVideoFrames) * 100
          : 0;

        setStats?.({
          streamType: "MSE",
          bandwidth,
          latency,
          totalFrames: totalVideoFrames,
          droppedFrames: droppedVideoFrames || undefined,
          decodedFrames: totalVideoFrames - droppedVideoFrames,
          droppedFrameRate,
        });
      }
    };

    const interval = setInterval(updateStats, 1000); // Update every second

    return () => {
      clearInterval(interval);
      setStats?.({
        streamType: "-",
        bandwidth: 0,
        latency: undefined,
        totalFrames: 0,
        droppedFrames: undefined,
        decodedFrames: 0,
        droppedFrameRate: 0,
      });
    };
  }, [setStats, getStats]);

  return (
    <div className="size-full">
      <video
        ref={videoRef}
        className={className}
        style={{
          objectFit:
            "var(--frigate-mse-object-fit, fill)" as CSSProperties["objectFit"],
        }}
        playsInline
        preload="auto"
        muted={!audioEnabled}
        onPause={handlePause}
        onProgress={onProgress}
      />
    </div>
  );
}

export default MSEPlayer;
