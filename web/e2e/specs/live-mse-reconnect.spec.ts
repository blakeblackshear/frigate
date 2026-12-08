import type { Page, WebSocketRoute } from "@playwright/test";
import { test, expect } from "../fixtures/frigate-test";

async function mockMse(page: Page) {
  const opened: WebSocketRoute[] = [];
  const negotiated: WebSocketRoute[] = [];
  const closed: WebSocketRoute[] = [];

  await page.routeWebSocket("**/live/webrtc/api/ws**", (socket) =>
    socket.close(),
  );
  await page.routeWebSocket("**/live/mse/api/ws?src=front_door", (socket) => {
    opened.push(socket);
    socket.onMessage((message) => {
      if (JSON.parse(message.toString()).type === "mse") {
        socket.send(
          JSON.stringify({
            type: "mse",
            value: 'video/mp4; codecs="avc1.640029"',
          }),
        );
        negotiated.push(socket);
      }
    });
    socket.onClose(() => closed.push(socket));
  });

  return { negotiated, opened, closed };
}

test.describe("MSE WebSocket recovery @mobile", () => {
  test.beforeEach(async ({ frigateApp }) => {
    await frigateApp.installDefaults({
      config: {
        go2rtc: {
          streams: { front_door: ["rtsp://127.0.0.1:8554/front_door"] },
        },
      },
    });
  });

  test("reopens the MSE WebSocket after an unexpected close", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    const { negotiated } = await mockMse(page);

    await frigateApp.goto("/#front_door");
    await expect.poll(() => negotiated.length).toBe(1);

    await negotiated[0].close({ code: 1011 });
    await expect.poll(() => negotiated.length, { timeout: 12_000 }).toBe(2);
  });

  test("stops the MSE WebSocket when leaving the live view", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await page.clock.install();
    const { negotiated, opened, closed } = await mockMse(page);

    await frigateApp.goto("/#front_door");
    await expect.poll(() => negotiated.length).toBe(1);

    const openedWhileLive = opened.length;
    await page.locator('a[href="/review"]').first().click();
    await expect(page).toHaveURL(/\/review/);
    await expect.poll(() => closed).toContain(negotiated[0]);
    await page.clock.fastForward(11_000);
    expect(opened).toHaveLength(openedWhileLive);
  });
});
