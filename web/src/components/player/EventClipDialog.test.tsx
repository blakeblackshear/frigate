import axios from "axios";
import { act } from "react";
import { createRoot, Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ReviewSegment } from "@/types/review";
import EventClipDialog from "./EventClipDialog";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

let root: Root;
const close = vi.fn();
const refresh = vi.fn();

beforeEach(() => {
  vi.clearAllMocks();
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  root = createRoot(document.createElement("div"));
  vi.spyOn(axios, "post").mockResolvedValue({});
});

afterEach(() => {
  act(() => root.unmount());
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function renderClip(end_time?: number) {
  const event = {
    id: "test",
    camera: "gate",
    start_time: 100,
    end_time,
  } as ReviewSegment;
  act(() =>
    root.render(
      <EventClipDialog event={event} onClose={close} onViewed={refresh} />,
    ),
  );
  return document.querySelector("video")!;
}

it("pads the clip, marks it viewed once on playback and closes on Escape", async () => {
  const video = renderClip(120);
  expect(video.src).toContain("/api/gate/start/95/end/125/clip.mp4");
  expect(axios.post).not.toHaveBeenCalled();
  await act(async () => {
    video.dispatchEvent(new Event("playing"));
    video.dispatchEvent(new Event("playing"));
  });
  expect(axios.post).toHaveBeenCalledTimes(1);
  expect(refresh).toHaveBeenCalledOnce();
  act(() => {
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
  });
  expect(close).toHaveBeenCalledOnce();
});

it("refreshes the end time on retry for an ongoing event", () => {
  const now = vi.spyOn(Date, "now").mockReturnValue(110000);
  const video = renderClip();
  expect(video.src).toContain("/end/110/");
  act(() => {
    video.dispatchEvent(new Event("error"));
  });
  now.mockReturnValue(115000);
  act(() =>
    document
      .querySelector<HTMLButtonElement>('[role="alert"] + button')!
      .click(),
  );
  expect(document.querySelector("video")?.src).toContain("/end/115/");
  expect(axios.post).not.toHaveBeenCalled();
});

it("closes on right click and suppresses the video context menu", () => {
  const video = renderClip(120);
  const click = new MouseEvent("contextmenu", {
    button: 2,
    bubbles: true,
    cancelable: true,
  });
  act(() => {
    video.dispatchEvent(click);
  });
  expect(click.defaultPrevented).toBe(true);
  expect(close).toHaveBeenCalledOnce();
  act(() => root.render(null));
  document.dispatchEvent(new MouseEvent("contextmenu", { button: 2 }));
  expect(close).toHaveBeenCalledOnce();
});
