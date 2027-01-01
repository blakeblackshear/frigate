import { baseUrl } from "@/api/baseUrl";
import {
  LiveHealthSample,
  LivePlayerError,
  PlayerStatsType,
  TwoWayTalkError,
  VideoResolutionType,
} from "@/types/live";
import { FrigateConfig } from "@/types/frigateConfig";
import { webRTCIceServers } from "@/utils/webrtcUtil";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import useSWR from "swr";

const STALL_TIMEOUT_S = 3;

type WebRtcPlayerProps = {
  className?: string;
  camera: string;
  playbackEnabled?: boolean;
  audioEnabled?: boolean;
  volume?: number;
  microphoneEnabled?: boolean;
  iOSCompatFullScreen?: boolean; // ios doesn't support fullscreen divs so we must support the video element
  pip?: boolean;
  getStats?: boolean;
  setStats?: (stats: PlayerStatsType) => void;
  setFullResolution?: React.Dispatch<React.SetStateAction<VideoResolutionType>>;
  onPlaying?: () => void;
  onError?: (error: LivePlayerError) => void;
  onHealthSample?: (sample: LiveHealthSample) => void;
  onMicrophoneError?: (error: TwoWayTalkError) => void;
};

export default function WebRtcPlayer({
  className,
  camera,
  playbackEnabled = true,
  audioEnabled = false,
  volume,
  microphoneEnabled = false,
  iOSCompatFullScreen = false,
  pip = false,
  getStats = false,
  setStats,
  setFullResolution,
  onPlaying,
  onError,
  onHealthSample,
  onMicrophoneError,
}: WebRtcPlayerProps) {
  // metadata

  const { data: config } = useSWR<FrigateConfig>("config");

  // Keyed on the serialized list so an unrelated config update doesn't
  // reconnect every WebRTC player.
  const iceServersKey = JSON.stringify(
    config?.go2rtc?.webrtc?.ice_servers ?? [],
  );
  const iceServers = useMemo(
    () => webRTCIceServers(JSON.parse(iceServersKey)),
    [iceServersKey],
  );

  const wsURL = useMemo(() => {
    return `${baseUrl.replace(/^http/, "ws")}live/webrtc/api/ws?src=${camera}`;
  }, [camera]);

  // error handler
  const handleError = useCallback(
    (error: LivePlayerError, description: string = "Unknown error") => {
      // eslint-disable-next-line no-console
      console.error(
        `${camera} - WebRTC error '${error}': ${description} See the documentation: https://docs.frigate.video/configuration/live/#live-player-error-messages`,
      );
      onError?.(error);
    },
    [camera, onError],
  );

  // camera states

  const pcRef = useRef<RTCPeerConnection | undefined>(undefined);
  const wsRef = useRef<WebSocket | null>(null);
  const videoRef = useRef<HTMLVideoElement | null>(null);
  // Separate sendonly-audio connection for two-way talk: go2rtc only wires the
  // backchannel from a connection's initial offer.
  const micPcRef = useRef<RTCPeerConnection | undefined>(undefined);
  const micWsRef = useRef<WebSocket | null>(null);
  const videoLoadTimeoutRef = useRef<NodeJS.Timeout>(undefined);

  const PeerConnection = useCallback(
    async (media: string) => {
      if (!videoRef.current) {
        return;
      }

      const pc = new RTCPeerConnection({
        bundlePolicy: "max-bundle",
        iceServers,
      });

      const localTracks = [];

      if (/camera|microphone/.test(media)) {
        const tracks = await getMediaTracks("user", {
          video: media.indexOf("camera") >= 0,
          audio: media.indexOf("microphone") >= 0,
        });
        tracks.forEach((track) => {
          pc.addTransceiver(track, { direction: "sendonly" });
          if (track.kind === "video") localTracks.push(track);
        });
      }

      if (media.indexOf("display") >= 0) {
        const tracks = await getMediaTracks("display", {
          video: true,
          audio: media.indexOf("speaker") >= 0,
        });
        tracks.forEach((track) => {
          pc.addTransceiver(track, { direction: "sendonly" });
          if (track.kind === "video") localTracks.push(track);
        });
      }

      if (/video|audio/.test(media)) {
        const tracks = ["video", "audio"]
          .filter((kind) => media.indexOf(kind) >= 0)
          .map(
            (kind) =>
              pc.addTransceiver(kind, { direction: "recvonly" }).receiver.track,
          );
        localTracks.push(...tracks);
      }

      videoRef.current.srcObject = new MediaStream(localTracks);
      return pc;
    },
    [videoRef, iceServers],
  );

  async function getMediaTracks(
    media: string,
    constraints: MediaStreamConstraints,
  ) {
    try {
      const stream =
        media === "user"
          ? await navigator.mediaDevices.getUserMedia(constraints)
          : await navigator.mediaDevices.getDisplayMedia(constraints);
      return stream.getTracks();
    } catch {
      return [];
    }
  }

  // Offer/answer/ICE exchange over the WebSocket; shared by both connections.
  const startSignaling = useCallback((pc: RTCPeerConnection, ws: WebSocket) => {
    ws.addEventListener("open", () => {
      pc.addEventListener("icecandidate", (ev) => {
        if (!ev.candidate) return;
        ws.send(
          JSON.stringify({
            type: "webrtc/candidate",
            value: ev.candidate.candidate,
          }),
        );
      });

      pc.createOffer()
        .then((offer) => pc.setLocalDescription(offer))
        .then(() => {
          ws.send(
            JSON.stringify({
              type: "webrtc/offer",
              value: pc.localDescription?.sdp,
            }),
          );
        });
    });

    ws.addEventListener("message", (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.type === "webrtc/candidate") {
        pc.addIceCandidate({ candidate: msg.value, sdpMid: "0" });
      } else if (msg.type === "webrtc/answer") {
        pc.setRemoteDescription({ type: "answer", sdp: msg.value });
      }
    });
  }, []);

  const connect = useCallback(
    async (aPc: Promise<RTCPeerConnection | undefined>) => {
      if (!aPc) {
        return;
      }

      const pc = await aPc;
      if (!pc) {
        return;
      }

      pcRef.current = pc;
      wsRef.current = new WebSocket(wsURL);
      startSignaling(pc, wsRef.current);
    },
    [wsURL, startSignaling],
  );

  useEffect(() => {
    if (!videoRef.current) {
      return;
    }

    if (!playbackEnabled) {
      return;
    }

    // No mic here. It's a separate connection, so toggling talk never reloads.
    const aPc = PeerConnection("video+audio");
    connect(aPc);

    return () => {
      if (wsRef.current) {
        wsRef.current.close();
        wsRef.current = null;
      }
      if (pcRef.current) {
        pcRef.current.close();
        pcRef.current = undefined;
      }
    };
  }, [camera, connect, PeerConnection, pcRef, videoRef, playbackEnabled]);

  // Backchannel connection, alive only while the mic is on.
  useEffect(() => {
    if (!microphoneEnabled || !playbackEnabled) {
      return;
    }

    let cancelled = false;

    (async () => {
      const tracks = await getMediaTracks("user", {
        video: false,
        audio: true,
      });

      if (cancelled) {
        tracks.forEach((track) => track.stop());
        return;
      }

      if (tracks.length === 0) {
        onMicrophoneError?.("microphone");
        return;
      }

      const pc = new RTCPeerConnection({
        bundlePolicy: "max-bundle",
        iceServers,
      });
      tracks.forEach((track) =>
        pc.addTransceiver(track, { direction: "sendonly" }),
      );

      micPcRef.current = pc;
      const ws = new WebSocket(wsURL);
      micWsRef.current = ws;
      startSignaling(pc, ws);

      // go2rtc sends an error instead of an answer when it can't attach the
      // microphone to the camera's backchannel.
      ws.addEventListener("message", (ev) => {
        const msg = JSON.parse(ev.data);
        if (msg.type !== "error" || cancelled) {
          return;
        }
        // eslint-disable-next-line no-console
        console.error(
          `${camera} - Two-way talk error: ${msg.value} See the documentation: https://docs.frigate.video/configuration/live/#two-way-talk`,
        );
        onMicrophoneError?.("refused");
      });
    })();

    return () => {
      cancelled = true;
      micPcRef.current?.getSenders().forEach((sender) => sender.track?.stop());
      if (micWsRef.current) {
        micWsRef.current.close();
        micWsRef.current = null;
      }
      if (micPcRef.current) {
        micPcRef.current.close();
        micPcRef.current = undefined;
      }
    };
  }, [
    microphoneEnabled,
    playbackEnabled,
    wsURL,
    startSignaling,
    iceServers,
    camera,
    onMicrophoneError,
  ]);

  // ios compat

  const [iOSCompatControls, setiOSCompatControls] = useState(false);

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

  useEffect(() => {
    if (!playbackEnabled) {
      return;
    }

    videoLoadTimeoutRef.current = setTimeout(() => {
      handleError("stalled", "WebRTC connection timed out.");
    }, 5000);

    return () => {
      if (videoLoadTimeoutRef.current) {
        clearTimeout(videoLoadTimeoutRef.current);
      }
    };
    // we know that these deps are correct
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [playbackEnabled]);

  const handleLoadedData = () => {
    if (videoLoadTimeoutRef.current) {
      clearTimeout(videoLoadTimeoutRef.current);
    }
    if (videoRef.current) {
      setFullResolution?.({
        width: videoRef.current.videoWidth,
        height: videoRef.current.videoHeight,
      });
    }
    onPlaying?.();
  };

  // stats, health samples, and stall detection

  const onHealthSampleRef = useRef(onHealthSample);
  const handleErrorRef = useRef(handleError);
  useEffect(() => {
    onHealthSampleRef.current = onHealthSample;
    handleErrorRef.current = handleError;
  }, [onHealthSample, handleError]);
  const sampleHealth = onHealthSample !== undefined;
  const watchForStalls = onError !== undefined;

  useEffect(() => {
    if (!pcRef.current || (!getStats && !sampleHealth && !watchForStalls)) {
      return;
    }

    let lastBytesReceived = 0;
    let lastTimestamp = 0;
    let lastFreezeSeconds: number | undefined;
    let lastFramesDecoded = 0;
    let secondsWithoutFrames = 0;

    const interval = setInterval(async () => {
      if (pcRef.current && videoRef.current && !videoRef.current.paused) {
        const report = await pcRef.current.getStats();
        let bytesReceived = 0;
        let timestamp = 0;
        let framesReceived = 0;
        let framesDecoded = 0;
        let freezeSeconds: number | undefined;

        report.forEach((stat) => {
          if (stat.type === "inbound-rtp" && stat.kind === "video") {
            bytesReceived = stat.bytesReceived;
            timestamp = stat.timestamp;
            framesReceived = stat.framesReceived;
            framesDecoded = stat.framesDecoded;
            freezeSeconds = stat.totalFreezesDuration;
          }
        });

        const timeDiff = (timestamp - lastTimestamp) / 1000; // in seconds

        if (getStats) {
          const bitrate =
            timeDiff > 0
              ? (bytesReceived - lastBytesReceived) / timeDiff / 1000
              : 0; // in kBps

          setStats?.({
            streamType: "WebRTC",
            bandwidth: Math.round(bitrate),
            totalFrames: framesReceived,
            droppedFrames: undefined,
            decodedFrames: framesDecoded,
            droppedFrameRate: undefined,
          });
        }

        if (
          sampleHealth &&
          lastTimestamp > 0 &&
          timeDiff > 0 &&
          document.visibilityState === "visible"
        ) {
          // freeze time does not depend on the camera's frame rate. A
          // freeze is credited only when it ends, so media goes negative
          // to carry its full length. Browsers without the field report
          // full delivery and rely on the stall watchdog
          const frozen =
            freezeSeconds !== undefined && lastFreezeSeconds !== undefined
              ? Math.max(0, freezeSeconds - lastFreezeSeconds)
              : 0;

          onHealthSampleRef.current?.({
            bytes: bytesReceived - lastBytesReceived,
            mediaSeconds: timeDiff - frozen,
            wallSeconds: timeDiff,
          });
        }

        lastBytesReceived = bytesReceived;
        lastTimestamp = timestamp;
        lastFreezeSeconds = freezeSeconds;

        // Chrome can stop sending progress events while a WebRTC stream is
        // still playing, so only the frame count shows a stall
        if (
          framesDecoded !== lastFramesDecoded ||
          document.visibilityState !== "visible"
        ) {
          secondsWithoutFrames = 0;
        } else if (framesDecoded > 0) {
          secondsWithoutFrames++;

          if (watchForStalls && secondsWithoutFrames === STALL_TIMEOUT_S) {
            handleErrorRef.current(
              "stalled",
              `Media playback has stalled after ${STALL_TIMEOUT_S} seconds due to insufficient buffering or a network interruption.`,
            );
          }
        }

        lastFramesDecoded = framesDecoded;
      } else {
        secondsWithoutFrames = 0;
      }
    }, 1000);

    return () => {
      clearInterval(interval);
      if (getStats) {
        setStats?.({
          streamType: "-",
          bandwidth: 0,
          totalFrames: 0,
          droppedFrames: undefined,
          decodedFrames: 0,
          droppedFrameRate: 0,
        });
      }
    };
    // we need to listen on the value of the ref
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pcRef, pcRef.current, getStats, sampleHealth, watchForStalls]);

  return (
    <video
      ref={videoRef}
      className={className}
      controls={iOSCompatControls}
      autoPlay
      playsInline
      muted={!audioEnabled}
      onLoadedData={handleLoadedData}
      onClick={
        iOSCompatFullScreen
          ? () => setiOSCompatControls(!iOSCompatControls)
          : undefined
      }
      onError={(e) => {
        if (
          // @ts-expect-error code does exist
          e.target.error.code == MediaError.MEDIA_ERR_NETWORK
        ) {
          handleError("startup", "Browser reported a network error.");
        }
      }}
    />
  );
}
