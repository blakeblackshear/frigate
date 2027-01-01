/**
 * History playback across an hour boundary -- HIGH tier.
 *
 * Each hour is its own playlist. Chrome doesn't autoplay a muted video
 * while it's hidden for loading, so the player has to start the next
 * hour itself.
 */

import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { test, expect } from "../fixtures/frigate-test";

const MOCK_DATA_DIR = resolve(
  dirname(fileURLToPath(import.meta.url)),
  "../fixtures/mock-data",
);
const VOD_INIT = readFileSync(resolve(MOCK_DATA_DIR, "vod-init.m4s"));
const VOD_SEGMENT = readFileSync(resolve(MOCK_DATA_DIR, "vod-segment.m4s"));

const SEGMENT_S = 10;

// a boundary well in the past, so neither hour is still recording
const hourMark = Math.floor(Date.now() / 3_600_000) * 3600 - 3 * 3600;

const PLAYLIST = `#EXTM3U
#EXT-X-VERSION:7
#EXT-X-TARGETDURATION:${SEGMENT_S}
#EXT-X-PLAYLIST-TYPE:VOD
#EXT-X-MAP:URI="init.mp4"
#EXTINF:${SEGMENT_S}.0,
segment.m4s
#EXT-X-ENDLIST
`;

test("muted playback continues into the next hour @high @mobile", async ({
  frigateApp,
}) => {
  const { page } = frigateApp;

  await page.route("**/api/preview/**", (route) =>
    route.fulfill({
      json: [hourMark - 3600, hourMark].map((start) => ({
        camera: "front_door",
        src: "/clips/previews/front_door/preview.mp4",
        type: "video/mp4",
        start,
        end: start + 3600,
      })),
    }),
  );
  await page.route("**/api/recordings/unavailable**", (route) =>
    route.fulfill({ json: [] }),
  );

  // one segment ending on the hour and one starting on it
  await page.route("**/api/*/recordings/coverage**", (route) => {
    const after = Number(
      new URL(route.request().url()).searchParams.get("after"),
    );
    const start = after >= hourMark ? hourMark : hourMark - SEGMENT_S;
    const span = { start_time: start, end_time: start + SEGMENT_S };
    const timeline = [{ ...span, duration: SEGMENT_S * 1000 }];

    return route.fulfill({
      json: {
        spans: [{ ...span, streams: ["main"] }],
        codecs_compatible: true,
        streams: {
          main: {
            video_codec: "vp9",
            audio_rate: null,
            audio_codec: null,
            has_audio: false,
            bitrate: 10_000,
          },
        },
        timelines: { auto: timeline, main: timeline, sub: [] },
      },
    });
  });

  let nextHourRequested = false;
  await page.route("**/vod/**", (route) => {
    const path = new URL(route.request().url()).pathname;

    if (path.endsWith(".m3u8")) {
      nextHourRequested ||= path.includes(`/start/${hourMark}/`);
      return route.fulfill({
        contentType: "application/vnd.apple.mpegurl",
        body: PLAYLIST,
      });
    }

    return route.fulfill({
      contentType: "video/mp4",
      body: path.endsWith("init.mp4") ? VOD_INIT : VOD_SEGMENT,
    });
  });

  // starting more than 2 s before the hour is what hides the player
  // while the next hour loads
  await frigateApp.goto(`/review?timestamp=front_door_${hourMark - 4}`);

  await expect.poll(() => nextHourRequested, { timeout: 15_000 }).toBe(true);

  const player = page.locator('video[src^="blob:"]');
  await expect(player).toHaveJSProperty("muted", true);
  await expect
    .poll(() => player.evaluate((video: HTMLVideoElement) => video.currentTime))
    .toBeGreaterThan(1);
  await expect(player).toBeVisible();
});
