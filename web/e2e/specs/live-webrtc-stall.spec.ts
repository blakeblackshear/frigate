/**
 * WebRTC stall detection in the single-camera view and on dashboard tiles.
 *
 * go2rtc is replaced by a second peer connection in the page that sends a
 * drawn canvas, so the player decodes real frames. Cutting the feed stops
 * the frames and leaves the connection open, as a dead camera would.
 */
import type { Page } from "@playwright/test";
import { test, expect, type FrigateApp } from "../fixtures/frigate-test";

// the mocked profile is admin, so useUserPersistence keys are namespaced
const LIVE_MODE_KEY = "front_door-preferred-live-mode:admin";
const STREAMING_KEY = "streaming-settings:admin";
const FPS = 15;

declare global {
  interface Window {
    cutWebRTCFeed: () => void;
  }
}

async function installGo2rtcPeer(page: Page) {
  await page.addInitScript((fps) => {
    const canvas = document.createElement("canvas");
    canvas.width = 320;
    canvas.height = 180;
    const context = canvas.getContext("2d")!;
    let hue = 0;
    setInterval(() => {
      hue = (hue + 5) % 360;
      context.fillStyle = `hsl(${hue} 80% 50%)`;
      context.fillRect(0, 0, canvas.width, canvas.height);
    }, 1000 / fps);

    let cut = false;
    const peers: RTCPeerConnection[] = [];
    window.cutWebRTCFeed = () => {
      cut = true;
      peers
        // the availability check's connection is already closed
        .filter((peer) => peer.connectionState !== "closed")
        .forEach((peer) =>
          peer.getSenders().forEach((sender) => sender.replaceTrack(null)),
        );
    };

    class Go2rtcSocket extends EventTarget {
      private peer = new RTCPeerConnection();

      constructor() {
        super();
        peers.push(this.peer);
        this.peer.addEventListener("icecandidate", (event) => {
          if (event.candidate) {
            this.reply("webrtc/candidate", event.candidate.candidate);
          }
        });
        setTimeout(() => this.dispatchEvent(new Event("open")));
      }

      private reply(type: string, value?: string) {
        this.dispatchEvent(
          new MessageEvent("message", {
            data: JSON.stringify({ type, value }),
          }),
        );
      }

      async send(data: string) {
        const { type, value } = JSON.parse(data);

        if (type === "webrtc/candidate") {
          await this.peer.addIceCandidate({ candidate: value, sdpMid: "0" });
          return;
        }

        await this.peer.setRemoteDescription({ type: "offer", sdp: value });
        if (!cut) {
          this.peer.addTrack(canvas.captureStream(fps).getVideoTracks()[0]);
        }
        await this.peer.setLocalDescription(await this.peer.createAnswer());
        this.reply("webrtc/answer", this.peer.localDescription?.sdp);
      }

      close() {
        this.peer.close();
      }
    }

    window.WebSocket = new Proxy(window.WebSocket, {
      construct: (target, args) =>
        String(args[0]).includes("/live/webrtc/api/ws")
          ? new Go2rtcSocket()
          : Reflect.construct(target, args),
    });
  }, FPS);
}

async function writeIdb(page: Page, key: string, value: unknown) {
  await page.evaluate(
    ([key, value]) =>
      new Promise<void>((resolve, reject) => {
        const request = indexedDB.open("keyval-store", 1);
        request.onupgradeneeded = () =>
          request.result.createObjectStore("keyval");
        request.onerror = () => reject(request.error);
        request.onsuccess = () => {
          const tx = request.result.transaction("keyval", "readwrite");
          tx.objectStore("keyval").put(value, key as string);
          tx.oncomplete = () => resolve();
          tx.onerror = () => reject(tx.error);
        };
      }),
    [key, value],
  );
}

/** Frames shown by the WebRTC player, or -1 when another player replaced it. */
function framesPlayed(page: Page) {
  return page.evaluate(() => {
    const video = [...document.querySelectorAll("video")].find(
      (element) => element.srcObject instanceof MediaStream,
    );
    return video?.getVideoPlaybackQuality().totalVideoFrames ?? -1;
  });
}

test.describe("WebRTC stall detection @critical @mobile", () => {
  test.use({ expectedErrors: [/WebRTC error 'stalled'/] });

  test.beforeEach(async ({ frigateApp }) => {
    await installGo2rtcPeer(frigateApp.page);
    // a tile can start on MSE until the saved settings load
    await frigateApp.page.routeWebSocket("**/live/mse/api/ws**", () => {});
    await frigateApp.installDefaults({
      config: {
        go2rtc: {
          streams: { front_door: ["rtsp://127.0.0.1:8554/front_door"] },
          webrtc: {
            candidates: ["127.0.0.1:8555"],
            // keeps the test from reaching the public default
            ice_servers: [{ urls: ["stun:127.0.0.1:3478"] }],
          },
        },
      },
    });
    await frigateApp.page.route("**/api/go2rtc/streams/**", (route) =>
      route.fulfill({
        json: {
          producers: [{ medias: ["video, recvonly, H264"] }],
          consumers: [],
        },
      }),
    );

    await frigateApp.goto("/");
  });

  async function openCamera(frigateApp: FrigateApp) {
    await writeIdb(frigateApp.page, LIVE_MODE_KEY, "webrtc");
    await frigateApp.goto("/#front_door");
    await frigateApp.page.reload();
  }

  async function openSmartTile(frigateApp: FrigateApp) {
    await writeIdb(frigateApp.page, STREAMING_KEY, {
      outdoor: {
        front_door: {
          streamName: "front_door",
          streamType: "smart",
          playerMode: "webrtc",
          compatibilityMode: false,
          playAudio: false,
          volume: 1,
        },
      },
    });
    await frigateApp.goto("/?group=outdoor");
    await frigateApp.page.reload();
  }

  // resent until the tile plays, since the page's socket may not be open yet
  async function playOnMotion(frigateApp: FrigateApp) {
    await expect
      .poll(
        () => {
          frigateApp.ws.send("front_door/motion", "ON");
          return framesPlayed(frigateApp.page);
        },
        { timeout: 10_000 },
      )
      .toBeGreaterThan(FPS);
  }

  test("a healthy stream keeps playing", async ({ frigateApp }) => {
    await openCamera(frigateApp);

    await expect
      .poll(() => framesPlayed(frigateApp.page), { timeout: 20_000 })
      .toBeGreaterThan(FPS * 6);
  });

  test("a stream that stops sending frames falls back", async ({
    frigateApp,
  }) => {
    await openCamera(frigateApp);

    await expect
      .poll(() => framesPlayed(frigateApp.page), { timeout: 10_000 })
      .toBeGreaterThan(FPS);

    await frigateApp.page.evaluate(() => window.cutWebRTCFeed());

    await expect
      .poll(() => framesPlayed(frigateApp.page), { timeout: 10_000 })
      .toBe(-1);
  });

  test("an idle smart streaming tile still plays WebRTC", async ({
    frigateApp,
  }) => {
    await openSmartTile(frigateApp);

    // past the connection timeout, which only applies once the tile connects
    const idleSince = Date.now();
    await expect
      .poll(() => Date.now() - idleSince, { timeout: 10_000 })
      .toBeGreaterThan(6_000);

    await playOnMotion(frigateApp);
  });

  test("a smart streaming tile that gets no video falls back", async ({
    frigateApp,
  }) => {
    await openSmartTile(frigateApp);

    await playOnMotion(frigateApp);

    // back to the still image, then active again with a dead feed
    frigateApp.ws.send("front_door/motion", "OFF");
    await expect(frigateApp.page.locator("video")).toBeHidden();
    await frigateApp.page.evaluate(() => window.cutWebRTCFeed());
    frigateApp.ws.send("front_door/motion", "ON");

    await expect
      .poll(() => framesPlayed(frigateApp.page), { timeout: 10_000 })
      .toBe(-1);
  });
});
