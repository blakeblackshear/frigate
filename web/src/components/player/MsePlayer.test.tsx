import { act } from "react";
import { createRoot, Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import MSEPlayer from "./MsePlayer";

vi.mock("@/hooks/use-user-persistence", () => ({
  useUserPersistence: () => [3],
}));

const sockets: Socket[] = [];
const sources: Source[] = [];
class Socket extends EventTarget {
  constructor(readonly url: string) {
    super();
    sockets.push(this);
  }
  send = vi.fn();
  close = vi.fn(() => this.dispatchEvent(new CloseEvent("close")));
  open() {
    this.dispatchEvent(new Event("open"));
  }
}
class Source extends EventTarget {
  static isTypeSupported = () => true;
  constructor() {
    super();
    sources.push(this);
  }
  addSourceBuffer = () => new EventTarget();
}

let root: Root;
let container: HTMLDivElement;
const failed = vi.fn();
const playing = vi.fn();
const render = (camera = "front", enabled = true) =>
  act(() =>
    root.render(
      <MSEPlayer
        camera={camera}
        playbackEnabled={enabled}
        onRetryExhausted={failed}
        onPlaying={playing}
      />,
    ),
  );
const advance = (ms: number) =>
  act(() => {
    vi.advanceTimersByTime(ms);
  });

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("WebSocket", Socket);
  vi.stubGlobal("MediaSource", Source);
  vi.stubGlobal(
    "URL",
    class extends URL {
      static createObjectURL = () => "blob:test";
      static revokeObjectURL = vi.fn();
    },
  );
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
  vi.spyOn(HTMLMediaElement.prototype, "load").mockImplementation(() => {});
  vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
});
afterEach(() => {
  act(() => root.unmount());
  container.remove();
  sockets.length = sources.length = 0;
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it("retries an early close exactly once despite a duplicate socket error", () => {
  render();
  act(() => {
    sockets[0].close();
    sockets[0].dispatchEvent(new Event("error"));
  });
  advance(500);
  expect(sockets).toHaveLength(2);
  act(() => sockets[0].open());
  expect(sources).toHaveLength(0);
});

it("limits a pending detail connection to three retries then reports failure", () => {
  render();
  advance(4999);
  expect(sockets[0].close).not.toHaveBeenCalled();
  advance(1);
  expect(sockets[0].close).toHaveBeenCalledOnce();
  advance(60000);
  expect(sockets).toHaveLength(4);
  expect(failed).toHaveBeenCalledOnce();
});

it("times out after eight seconds without a frame even after successful negotiation", () => {
  render();
  act(() => {
    sockets[0].open();
    sources[0].dispatchEvent(new Event("sourceopen"));
    sockets[0].dispatchEvent(
      new MessageEvent("message", {
        data: JSON.stringify({ type: "mse", value: "video/mp4" }),
      }),
    );
  });
  expect(sockets[0].send).toHaveBeenCalledOnce();
  advance(7999);
  expect(sockets[0].close).not.toHaveBeenCalled();
  advance(501);
  expect(sockets).toHaveLength(2);
  expect(playing).not.toHaveBeenCalled();
});

it("clears the deadline on a decoded frame and restores the retry budget", () => {
  render();
  advance(18500);
  expect(sockets).toHaveLength(4);
  act(() => {
    sockets[3].open();
    const video = container.querySelector("video")!;
    Object.defineProperty(video, "readyState", { value: 2 });
    video.dispatchEvent(new Event("loadeddata"));
  });
  advance(30000);
  expect(playing).toHaveBeenCalledOnce();
  expect(sockets).toHaveLength(4);
  act(() => {
    sockets[3].close();
  });
  advance(500);
  expect(sockets).toHaveLength(5);
  expect(failed).not.toHaveBeenCalled();
});

it("ignores stale sourceopen events and cancels retries on grid suspension", () => {
  render();
  act(() => sockets[0].open());
  render("back");
  act(() => {
    sockets[1].open();
    sources[0].dispatchEvent(new Event("sourceopen"));
  });
  expect(sockets[1].send).not.toHaveBeenCalled();
  act(() => {
    sockets[1].close();
  });
  render("back", false);
  advance(60000);
  expect(sockets).toHaveLength(2);
  expect(failed).not.toHaveBeenCalled();
});
