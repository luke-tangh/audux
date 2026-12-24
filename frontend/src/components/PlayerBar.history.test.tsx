import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { api } from "../api";
import { DialogProvider } from "./dialog/UnifiedDialog";
import { LocaleProvider } from "../i18n/LocaleProvider";
import type { AudioItem, PlaybackEvent } from "../types";
import PlayerBar from "./PlayerBar";

vi.mock("../api", () => ({
  api: {
    audioFileUrl: vi.fn(() => "http://127.0.0.1/audio.mp3"),
    updatePlaybackPosition: vi.fn().mockResolvedValue({ ok: true }),
    startPlaybackEvent: vi.fn(),
    updatePlaybackEvent: vi.fn()
  }
}));

const audio: AudioItem = {
  id: 7,
  media_version: "fixture", cover_revision: "cover",
  file_path: "/library/history.mp3",
  file_name: "history.mp3",
  title_user: "History",
  duration_seconds: 120,
  transcript_status: "none",
  ai_status: "none",
  play_count: 0,
  last_position_seconds: 0,
  is_favorite: false,
  is_missing: false,
  created_at: "2026-08-18T00:00:00",
  updated_at: "2026-08-18T00:00:00"
};

const playbackEvent: PlaybackEvent = {
  media_version: audio.media_version,
  id: 44,
  audio_id: audio.id,
  started_at: "2026-08-18T00:00:00",
  start_position_seconds: 0,
  end_position_seconds: 0,
  listened_seconds: 0,
  completed: false
};

beforeEach(() => {
  vi.mocked(api.startPlaybackEvent).mockResolvedValue(playbackEvent);
  vi.mocked(api.updatePlaybackEvent).mockResolvedValue(playbackEvent);
  vi.mocked(api.updatePlaybackPosition).mockReset().mockResolvedValue({ ok: true });
  vi.stubGlobal("HTMLMediaElement", window.HTMLMediaElement);
  vi.spyOn(window.HTMLMediaElement.prototype, "load").mockImplementation(() => undefined);
  vi.spyOn(window.HTMLMediaElement.prototype, "pause").mockImplementation(() => undefined);
});

describe("PlayerBar listening history", () => {
  function player(onPositionSaved: (id: number, position: number, version: string) => void) {
    const { container } = render(
      <LocaleProvider>
        <DialogProvider>
          <PlayerBar
            audio={audio}
            queue={[audio]}
            queueIndex={0}
            playRequestId={0}
            canPrevious={false}
            canNext={false}
            onPrevious={vi.fn()}
            onNext={vi.fn()}
            onQueueSelect={vi.fn()}
            onQueueRemove={vi.fn()}
            onQueueMove={vi.fn()}
            onQueueClear={vi.fn()}
            onPositionSaved={onPositionSaved}
          />
        </DialogProvider>
      </LocaleProvider>
    );
    const element = container.querySelector("audio") as HTMLAudioElement;
    return element;
  }

  it.each(["switch", "replay", "continue"])("finishes once for the same playback instance during %s", async change => {
    let release!: () => void;
    const saved = new Promise<void>(resolve => { release = resolve; });
    vi.mocked(api.updatePlaybackPosition).mockImplementationOnce(async () => {
      await saved;
      return { ok: true };
    });
    const onNext = vi.fn();
    const queue = [audio, { ...audio, id: 8 }, { ...audio, id: 9 }];
    const playerFor = (index: number, sequence: number) => (
      <LocaleProvider><DialogProvider>
        <PlayerBar audio={queue[index]} queue={queue} queueIndex={index} playRequestId={sequence}
          canPrevious={index > 0} canNext={index < 2} onNext={onNext} onPrevious={vi.fn()}
          onQueueSelect={vi.fn()} onQueueRemove={vi.fn()} onQueueMove={vi.fn()}
          onQueueClear={vi.fn()} onPositionSaved={vi.fn()} />
      </DialogProvider></LocaleProvider>
    );
    const view = render(playerFor(0, 0));
    const element = view.container.querySelector("audio")!;
    fireEvent.loadedMetadata(element);
    fireEvent.ended(element);
    fireEvent.ended(element);
    await waitFor(() => expect(api.updatePlaybackPosition).toHaveBeenCalledTimes(1));
    if (change !== "continue") view.rerender(playerFor(change === "switch" ? 2 : 0, 1));
    await act(async () => release());
    expect(onNext).toHaveBeenCalledTimes(change === "continue" ? 1 : 0);
    if (change === "continue") expect(onNext).toHaveBeenCalledWith("ended");
  });

  it("waits for the latest source before playing an explicit hit and ignores saved progress", async () => {
    const play = vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
    const props = {
      audio: { ...audio, last_position_seconds: 118 }, queue: [audio], queueIndex: 0,
      canNext: false, canPrevious: false, onNext: vi.fn(), onPrevious: vi.fn(),
      onQueueSelect: vi.fn(), onQueueRemove: vi.fn(), onQueueMove: vi.fn(),
      onQueueClear: vi.fn(), onPositionSaved: vi.fn()
    };
    const request = (id: number, seconds: number) => (
      <LocaleProvider><DialogProvider>
        <PlayerBar {...props} playRequestId={id} playStartSeconds={seconds} />
      </DialogProvider></LocaleProvider>
    );
    const view = render(request(1, 12));
    view.rerender(request(2, 8));
    const element = view.container.querySelector("audio")!;
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(play).not.toHaveBeenCalled();
    fireEvent.loadedMetadata(element);
    expect(element.currentTime).toBe(8);
    expect(play).toHaveBeenCalledTimes(1);
    play.mockRestore();
  });

  it("starts no history event when the recording cannot load", async () => {
    vi.mocked(api.startPlaybackEvent).mockClear();
    const element = player(vi.fn());
    fireEvent.play(element);
    fireEvent.error(element);
    expect(await screen.findByText(/无法播放这条录音|Recording unavailable/)).toBeInTheDocument();
    expect(api.startPlaybackEvent).not.toHaveBeenCalled();
    expect(api.audioFileUrl).toHaveBeenCalledWith(audio.id, audio.media_version);
  });

  it("saves a return seek even when the intermediate position is still queued", async () => {
    const saved = vi.fn();
    const element = player(saved);
    element.currentTime = 12;
    fireEvent.pause(element);
    await waitFor(() => expect(saved).toHaveBeenCalledTimes(1));
    let finish!: () => void;
    vi.mocked(api.updatePlaybackPosition).mockImplementationOnce(() =>
      new Promise(resolve => { finish = () => resolve({ ok: true }); }));
    element.currentTime = 25;
    fireEvent.pause(element);
    await waitFor(() => expect(finish).toBeDefined());
    element.currentTime = 12;
    fireEvent.pause(element);
    await act(async () => finish());
    await waitFor(() => expect(saved.mock.calls.map(call => call[1])).toEqual([12, 25, 12]));
  });

  it("retries the same playback position after a failed save", async () => {
    const error = new Error("backend unavailable");
    vi.mocked(api.updatePlaybackPosition)
      .mockRejectedValueOnce(error)
      .mockResolvedValueOnce({ ok: true });
    const onPositionSaved = vi.fn();
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    const element = player(onPositionSaved);
    element.currentTime = 12;

    fireEvent.pause(element);
    await waitFor(() => expect(api.updatePlaybackPosition).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(console.error).toHaveBeenCalledWith(error));

    fireEvent.pause(element);
    await waitFor(() => expect(api.updatePlaybackPosition).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(onPositionSaved).toHaveBeenCalledWith(audio.id, 12, audio.media_version));
  });

  it("starts on real playback and records active wall-clock time across pause and close", async () => {
    let now = 1_000;
    vi.spyOn(Date, "now").mockImplementation(() => now);
    const { container, unmount } = render(
      <LocaleProvider>
        <DialogProvider>
          <PlayerBar
            audio={audio}
            queue={[audio]}
            queueIndex={0}
            playRequestId={0}
            canPrevious={false}
            canNext={false}
            onPrevious={vi.fn()}
            onNext={vi.fn()}
            onQueueSelect={vi.fn()}
            onQueueRemove={vi.fn()}
            onQueueMove={vi.fn()}
            onQueueClear={vi.fn()}
            onPositionSaved={vi.fn()}
          />
        </DialogProvider>
      </LocaleProvider>
    );
    const element = container.querySelector("audio") as HTMLAudioElement;

    expect(api.startPlaybackEvent).not.toHaveBeenCalled();
    fireEvent.playing(element);
    await waitFor(() => expect(api.startPlaybackEvent).toHaveBeenCalledWith(audio.id, 0, audio.media_version));

    now = 4_500;
    element.currentTime = 3.5;
    fireEvent.pause(element);
    await waitFor(() => expect(api.updatePlaybackEvent).toHaveBeenCalledWith(
      playbackEvent.id,
      expect.objectContaining({
        listened_seconds: 3.5,
        end_position_seconds: 3.5,
        finish: false,
        end_reason: "paused"
      })
    ));

    await act(async () => unmount());
    expect(api.updatePlaybackEvent).toHaveBeenLastCalledWith(
      playbackEvent.id,
      expect.objectContaining({
        listened_seconds: 3.5,
        finish: true,
        end_reason: "track_change"
      })
    );
  });
});
