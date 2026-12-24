import { act, renderHook, waitFor } from "@testing-library/react";
import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { AudioItem } from "../../types";
import {
  PLAYBACK_SESSION_STORAGE_KEY,
  usePlaybackQueue
} from "./usePlaybackQueue";

const mocks = vi.hoisted(() => ({
  confirm: vi.fn(),
  ensureBackendReady: vi.fn(),
  notify: vi.fn(),
  resolvePlaybackQueue: vi.fn()
}));

vi.mock("../../api", () => ({
  api: {
    resolvePlaybackQueue: mocks.resolvePlaybackQueue
  }
}));

vi.mock("../../components/dialog/UnifiedDialog", () => ({
  useDialog: () => ({ confirm: mocks.confirm })
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, values?: { count?: number; error?: string }) =>
      values?.count !== undefined
        ? `${key}:${values.count}`
        : values?.error !== undefined
          ? `${key}:${values.error}`
          : key
  })
}));

function audio(id: number): AudioItem {
  return {
    id,
    media_version: "fixture", cover_revision: "cover",
    file_path: `/library/${id}.mp3`,
    file_name: `${id}.mp3`,
    transcript_status: "none",
    ai_status: "none",
    play_count: 0,
    last_position_seconds: 0,
    is_favorite: false,
    is_missing: false,
    created_at: "2026-08-19T00:00:00Z",
    updated_at: "2026-08-19T00:00:00Z"
  };
}

function useQueueHarness(initialItems: AudioItem[] = [], validationToken = 0) {
  const [audioItems, setAudioItems] = useState(initialItems);
  const [selected, setSelected] = useState<AudioItem | null>(null);
  const queue = usePlaybackQueue({
    audioItems,
    setAudioItems,
    setSelected,
    ensureBackendReady: mocks.ensureBackendReady,
    validationToken,
    notify: mocks.notify
  });

  return { ...queue, audioItems, selected, setSelected };
}

describe("usePlaybackQueue", () => {
  it("retains progress saved during validation for every occurrence while removing changed media", async () => {
    const initial = [audio(1), audio(1), audio(2)];
    let release!: (data: { items: AudioItem[]; skipped: [] }) => void;
    const response = new Promise(resolve => { release = resolve; });
    const { result, rerender } = renderHook(token => useQueueHarness(initial, token), { initialProps: 0 });
    await act(async () => result.current.playAudio(initial[0], initial));
    mocks.resolvePlaybackQueue.mockReturnValueOnce(response);
    rerender(1);
    await waitFor(() => expect(mocks.resolvePlaybackQueue).toHaveBeenCalled());
    act(() => result.current.handlePlaybackPositionSaved(1, 41, "fixture"));
    await act(async () => release({ items: [initial[0], { ...audio(2), media_version: "changed" }], skipped: [] }));
    expect(result.current.playing?.last_position_seconds).toBe(41);
    expect(result.current.audioItems[0].last_position_seconds).toBe(41);
    expect(result.current.playbackQueue.map(row => row.last_position_seconds)).toEqual([41, 41]);
  });

  it.each([true, false])("a manual Next supersedes an earlier reference (success=%s)", async success => {
    const items = [audio(1), audio(2)];
    const { result } = renderHook(() => useQueueHarness(items));
    await act(async () => result.current.playAudio(items[0], items));
    let finish!: () => void;
    mocks.resolvePlaybackQueue.mockReturnValueOnce(new Promise((ok, fail) => {
      finish = () => success ? ok({ items: [audio(3)], skipped: [] }) : fail(new Error("stale"));
    }));
    let pending!: Promise<void>;
    const advance = result.current.playNext;
    act(() => { pending = result.current.playReferencedAudio(3, 8, "fixture"); });
    act(() => result.current.playNext("manual"));
    expect(result.current.playing?.id).toBe(2);
    await act(async () => { finish(); await pending; });
    act(() => advance("ended"));
    expect(result.current.playing?.id).toBe(2);
    expect(mocks.notify).not.toHaveBeenCalled();
  });

  it("asks for a scan if the file behind a reference was replaced", async () => {
    const { result } = renderHook(() => useQueueHarness());
    mocks.resolvePlaybackQueue.mockResolvedValueOnce({ items: [], skipped: [{ audio_id: 1, reason: "media_changed" }] });
    await act(async () => result.current.playReferencedAudio(1, 2, "fixture"));
    expect(mocks.notify).toHaveBeenCalledWith("queue.mediaChanged", "error");
    expect(result.current.playing).toBeNull();
  });

  it.each(["move", "remove"])("ignores an old advance callback after queue %s", async change => {
    const items = [audio(1), audio(2), audio(3)];
    const { result } = renderHook(() => useQueueHarness(items));
    await act(async () => result.current.playAudio(items[0], items));
    const advance = result.current.playNext;
    if (change === "move") act(() => result.current.moveQueueItem(2, 1));
    else await act(async () => result.current.removeQueueItem(1));
    act(() => advance("ended"));
    expect(result.current.playing?.id).toBe(1);
    expect(result.current.playbackQueue[1].id).toBe(3);
  });

  beforeEach(() => {
    mocks.confirm.mockReset();
    mocks.ensureBackendReady.mockReset().mockResolvedValue(undefined);
    mocks.notify.mockReset();
    mocks.resolvePlaybackQueue.mockReset();
  });

  it("skips replaced recordings and preserves the next surviving occurrence on reload", async () => {
    window.localStorage.setItem(PLAYBACK_SESSION_STORAGE_KEY, JSON.stringify({
      version: 2, audio_ids: [1, 2, 1], media_versions: ["old", "fixture", "fixture"],
      current_audio_id: 1, current_index: 0
    }));
    mocks.resolvePlaybackQueue.mockResolvedValue({ items: [audio(1), audio(2)], skipped: [] });
    const { result } = renderHook(() => useQueueHarness());
    await waitFor(() => expect(result.current.playing?.id).toBe(2));
    expect(result.current.playbackQueue.map(item => item.id)).toEqual([2, 1]);
    expect(mocks.notify).toHaveBeenCalledWith("queue.restoredSkipped:1", "info");
  });

  it("restores the selected occurrence after resolving each audio id once", async () => {
    window.localStorage.setItem(PLAYBACK_SESSION_STORAGE_KEY, JSON.stringify({
      version: 2, media_versions: ["fixture", "fixture", "fixture", "fixture"], audio_ids: [1, 2, 1, 3], current_audio_id: 1, current_index: 2
    }));
    mocks.resolvePlaybackQueue.mockResolvedValue({ items: [audio(1), audio(2), audio(3)], skipped: [] });
    const { result } = renderHook(() => useQueueHarness());
    await waitFor(() => expect(result.current.playingIndex).toBe(2));
    expect(mocks.resolvePlaybackQueue).toHaveBeenCalledWith([1, 2, 3]);
    expect(result.current.playbackQueue.map(row => row.id)).toEqual([1, 2, 1, 3]);
    act(() => result.current.playNext());
    expect(result.current.playing?.id).toBe(3);
  });

  it("restores surviving queue items and selects the nearest current item", async () => {
    window.localStorage.setItem(
      PLAYBACK_SESSION_STORAGE_KEY,
      JSON.stringify({
        version: 2,
        media_versions: ["fixture", "fixture", "fixture"],
        audio_ids: [1, 2, 3],
        current_audio_id: 2
      })
    );
    mocks.resolvePlaybackQueue
      .mockResolvedValueOnce({ items: [audio(1), audio(3)], skipped: [2] })
      .mockResolvedValueOnce({ items: [audio(1), audio(3)], skipped: [] });

    const { result } = renderHook(() => useQueueHarness());

    await waitFor(() => expect(result.current.playbackQueue.map((item) => item.id)).toEqual([1, 3]));
    expect(result.current.playing?.id).toBe(3);
    expect(result.current.playingIndex).toBe(1);
    expect(mocks.notify).toHaveBeenCalledWith("queue.restoredSkipped:1", "info");

    await waitFor(() => expect(mocks.resolvePlaybackQueue).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(
      JSON.parse(window.localStorage.getItem(PLAYBACK_SESSION_STORAGE_KEY) ?? "null")
    ).toEqual({
      version: 2,
      media_versions: ["fixture", "fixture"],
      audio_ids: [1, 3],
      current_audio_id: 3,
      current_index: 1
    }));
  });

  it("binds an explicit seek to one play request and clears it on ordinary play", async () => {
    const items = [audio(1), audio(2)];
    const { result } = renderHook(() => useQueueHarness(items));
    await act(async () => result.current.playAudioAt(items[1], 12));
    expect(result.current.playStartSeconds).toBe(12);
    await act(async () => result.current.playAudioAt(items[1], 0));
    expect(result.current.playStartSeconds).toBe(0);
    await act(async () => result.current.playAudio(items[0]));
    expect(result.current.playStartSeconds).toBeUndefined();
  });

  it.each(["switch", "clear", "reorder"])("keeps a newer %s during initial restoration", async action => {
    window.localStorage.setItem(PLAYBACK_SESSION_STORAGE_KEY, JSON.stringify({
      version: 2, media_versions: ["fixture"], audio_ids: [1], current_audio_id: 1
    }));
    let release!: (value: unknown) => void;
    mocks.resolvePlaybackQueue.mockImplementationOnce(() => new Promise(done => { release = done; }))
      .mockImplementation(async (ids: number[]) => ({ items: ids.map(audio), skipped: [] }));
    const items = [audio(2), audio(3)];
    const { result } = renderHook(() => useQueueHarness(items));
    await waitFor(() => expect(release).toBeDefined());
    await act(async () => result.current.playAudio(items[0], items));
    mocks.confirm.mockResolvedValue(true);
    if (action === "clear") await act(async () => result.current.clearQueue());
    if (action === "reorder") act(() => result.current.moveQueueItem(0, 1));
    await act(async () => release({ items: [audio(1)], skipped: [] }));
    const ids = action === "switch" ? [2, 3] : action === "clear" ? [] : [3, 2];
    expect(result.current.playbackQueue.map(item => item.id)).toEqual(ids);
    expect(result.current.playing?.id).toBe(action === "clear" ? undefined : 2);
    const saved = window.localStorage.getItem(PLAYBACK_SESSION_STORAGE_KEY);
    expect(saved ? JSON.parse(saved).audio_ids : []).toEqual(ids);
  });

  it.each([499, 500, 501, 1001])("validates a %i-track queue in bounded chunks", async count => {
    const items = Array.from({ length: count }, (_, i) => audio(i + 1));
    const { result, rerender } = renderHook(token => useQueueHarness(items, token), { initialProps: 0 });
    await act(async () => result.current.playAudio(items[count - 1], items));
    mocks.resolvePlaybackQueue.mockImplementation(async (ids: number[]) => ({
      items: ids.filter(id => id !== 1).map(audio), skipped: []
    }));
    rerender(1);
    await waitFor(() => expect(result.current.playbackQueue).toHaveLength(count - 1));
    const pages = mocks.resolvePlaybackQueue.mock.calls.map(([ids]) => ids);
    expect(pages.every(ids => ids.length <= 500)).toBe(true);
    expect(pages.flat()).toEqual(items.map(item => item.id));
    expect(result.current.playing?.id).toBe(count);
    expect(result.current.playingIndex).toBe(count - 2);
  });

  it("preserves the complete queue and current choice if the second page fails", async () => {
    const items = Array.from({ length: 501 }, (_, i) => audio(i + 1));
    const { result, rerender } = renderHook(token => useQueueHarness(items, token), { initialProps: 0 });
    await act(async () => result.current.playAudio(items[0], items));
    let fail!: (error: Error) => void;
    mocks.resolvePlaybackQueue.mockResolvedValueOnce({ items: items.slice(1, 500), skipped: [] })
      .mockImplementationOnce(() => new Promise((_, reject) => { fail = reject; }));
    rerender(1);
    await waitFor(() => expect(fail).toBeDefined());
    act(() => result.current.playNext());
    const error = vi.spyOn(console, "error").mockImplementation(() => {});
    try {
      await act(async () => fail(new Error("unavailable")));
      expect(result.current.playing?.id).toBe(2);
      expect(result.current.playbackQueue).toHaveLength(501);
    } finally {
      error.mockRestore();
    }
  });

  it("preserves the stored session when restoration fails", async () => {
    const stored = JSON.stringify({
      version: 2,
      media_versions: ["fixture", "fixture"],
      audio_ids: [1, 2],
      current_audio_id: 1
    });
    window.localStorage.setItem(PLAYBACK_SESSION_STORAGE_KEY, stored);
    mocks.resolvePlaybackQueue.mockRejectedValue(new Error("backend unavailable"));

    renderHook(() => useQueueHarness());

    await waitFor(() => expect(mocks.notify).toHaveBeenCalledWith(
      "queue.restoreFailed:backend unavailable",
      "error"
    ));
    expect(window.localStorage.getItem(PLAYBACK_SESSION_STORAGE_KEY)).toBe(stored);
  });

  it("verifies evidence on click even when the queued copy appears valid", async () => {
    const original = audio(1);
    const replacement = { ...original, media_version: "replacement" };
    const { result } = renderHook(() => useQueueHarness([original]));
    act(() => result.current.addToQueue(original));
    mocks.resolvePlaybackQueue.mockResolvedValueOnce({ items: [replacement], skipped: [] });
    await act(async () => result.current.playReferencedAudio(1, 2, original.media_version));
    expect(result.current.playRequestId).toBe(0);
    expect(result.current.playing).toBeNull();
    expect(mocks.notify).toHaveBeenCalledWith("organization.evidenceUnavailable", "error");
    mocks.resolvePlaybackQueue.mockResolvedValueOnce({ items: [replacement], skipped: [] });
    await act(async () => result.current.playReferencedAudio(1, 2, replacement.media_version));
    expect(result.current.playing?.media_version).toBe("replacement");
    expect(result.current.playRequestId).toBe(1);
  });

  it("discards a late evidence lookup when the user has chosen another track", async () => {
    const items = [audio(1), audio(2)];
    const { result } = renderHook(() => useQueueHarness(items));
    let resolve!: (value: unknown) => void;
    mocks.resolvePlaybackQueue.mockImplementationOnce(() => new Promise(done => { resolve = done; }));
    const playback = result.current.playReferencedAudio(1, 2, "fixture");
    await act(async () => result.current.playAudio(items[1], items));
    await act(async () => {
      resolve({ items: [items[0]], skipped: [] });
      await playback;
    });
    expect(result.current.playing?.id).toBe(2);
    expect(result.current.playRequestId).toBe(1);
  });

  it.each(["switch", "remove", "clear", "unavailable"])("merges late validation after %s", async action => {
    const items = [audio(1), audio(2)];
    const { result, rerender } = renderHook(token => useQueueHarness(items, token), { initialProps: 0 });
    await act(async () => result.current.playAudio(items[0], items));
    let resolve!: (value: unknown) => void;
    mocks.resolvePlaybackQueue.mockImplementationOnce(() => new Promise(done => { resolve = done; }));
    rerender(1);
    await waitFor(() => expect(resolve).toBeDefined());
    mocks.confirm.mockResolvedValue(true);
    await act(async () => {
      if (action === "switch") result.current.playNext();
      if (action === "remove") await result.current.removeQueueItem(0);
      if (action === "clear") await result.current.clearQueue();
    });
    const request = result.current.playRequestId;
    const missing = action === "unavailable";
    await act(async () => resolve({ items: missing ? items.slice(1) : items, skipped: missing ? [1] : [] }));
    expect(result.current.playing?.id).toBe(action === "clear" ? undefined : 2);
    expect(result.current.playRequestId).toBe(action === "switch" || action === "remove" ? request : 0);
    expect(result.current.playbackQueue).toHaveLength(action === "clear" ? 0 : action === "switch" ? 2 : 1);
  });

  it("plays the inspected target even when filters exclude it or show another version", async () => {
    const target = audio(2);
    const other = { ...target, media_version: "changed" };
    const { result } = renderHook(() => useQueueHarness([audio(1), other]));
    await act(async () => result.current.playAudio(target));
    expect(result.current.playing).toEqual(target);
    expect(result.current.playbackQueue).toEqual([target]);
  });

  it("keeps the selected occurrence of a repeated recording through revalidation", async () => {
    const queue = [1, 2, 1, 3].map((id, index) => ({ ...audio(id), playlist_item_id: index + 1 }));
    const { result, rerender } = renderHook(token => useQueueHarness(queue, token), { initialProps: 0 });
    await act(async () => result.current.playAudio(queue[2]));
    expect(result.current.playingIndex).toBe(2);
    mocks.resolvePlaybackQueue.mockResolvedValue({ items: [audio(1), audio(2), audio(3)], skipped: [] });
    await act(async () => rerender(1));
    expect(result.current.playbackQueue).toEqual(queue);
    expect(result.current.playingIndex).toBe(2);
    act(() => result.current.playNext());
    expect(result.current.playing?.id).toBe(3);
    act(() => result.current.playQueueIndex(0));
    act(() => result.current.playNext());
    expect(result.current.playing?.id).toBe(2);
  });

  it("advances to the next item when the current queue entry is removed", async () => {
    const items = [audio(1), audio(2), audio(3)];
    const { result } = renderHook(() => useQueueHarness(items));

    await act(async () => result.current.playAudio(items[1], items));
    expect(result.current.playing?.id).toBe(2);
    expect(result.current.playingIndex).toBe(1);
    expect(result.current.playRequestId).toBe(1);

    await act(async () => result.current.removeQueueItem(1));
    expect(result.current.playbackQueue.map((item) => item.id)).toEqual([1, 3]);
    expect(result.current.playing?.id).toBe(3);
    expect(result.current.selected).toBeNull();
    expect(result.current.playingIndex).toBe(1);
    expect(result.current.playRequestId).toBe(2);
    expect(mocks.notify).toHaveBeenLastCalledWith("queue.removedCurrent", "info");
  });

  it("keeps the current item stable while queue entries are reordered", async () => {
    const items = [audio(1), audio(2), audio(3)];
    const { result } = renderHook(() => useQueueHarness(items));
    await act(async () => result.current.playAudio(items[1], items));

    act(() => result.current.moveQueueItem(0, 2));
    expect(result.current.playbackQueue.map((item) => item.id)).toEqual([2, 3, 1]);
    expect(result.current.playing?.id).toBe(2);
    expect(result.current.playingIndex).toBe(0);

    act(() => result.current.moveQueueItem(0, 2));
    expect(result.current.playbackQueue.map((item) => item.id)).toEqual([3, 1, 2]);
    expect(result.current.playing?.id).toBe(2);
    expect(result.current.playingIndex).toBe(2);
  });

  it("moves only the requested playlist entry when scheduling the next track", async () => {
    const queue = [1, 2, 1, 3].map((id, index) => ({ ...audio(id), playlist_item_id: index + 1 }));
    const { result } = renderHook(() => useQueueHarness(queue));
    await act(async () => result.current.playAudio(queue[2]));
    act(() => result.current.playNextAudio(queue[0]));
    expect(result.current.playbackQueue.map(item => item.playlist_item_id)).toEqual([2, 3, 1, 4]);
    expect(result.current.playingIndex).toBe(1);
    act(() => result.current.playNext());
    expect(result.current.playing?.playlist_item_id).toBe(1);
    act(() => result.current.playNext());
    expect(result.current.playing?.id).toBe(3);
  });

  it("moves an existing item directly after the current item", async () => {
    const items = [audio(1), audio(2), audio(3), audio(4)];
    const { result } = renderHook(() => useQueueHarness(items));
    await act(async () => result.current.playAudio(items[1], items));

    act(() => result.current.playNextAudio(items[3]));
    expect(result.current.playbackQueue.map((item) => item.id)).toEqual([1, 2, 4, 3]);
    expect(result.current.playingIndex).toBe(1);
    expect(mocks.notify).toHaveBeenLastCalledWith("queue.playNext", "success");

    act(() => result.current.playNextAudio(items[1]));
    expect(result.current.playbackQueue.map((item) => item.id)).toEqual([1, 2, 4, 3]);
    expect(mocks.notify).toHaveBeenLastCalledWith("queue.playing", "info");
  });

  it("patches playback position across every item collection", async () => {
    const items = [audio(1), audio(2)];
    const { result } = renderHook(() => useQueueHarness(items));
    await act(async () => result.current.playAudio(items[1], items));

    act(() => result.current.setSelected(items[1]));
    act(() => result.current.handlePlaybackPositionSaved(2, 21, "retired"));
    expect(result.current.playing?.last_position_seconds).toBe(items[1].last_position_seconds);
    act(() => result.current.handlePlaybackPositionSaved(2, 37.5, "fixture"));

    const changedItems = [
      result.current.audioItems[1],
      result.current.playbackQueue[1],
      result.current.selected,
      result.current.playing
    ];
    for (const item of changedItems) {
      expect(item).toMatchObject({
        id: 2,
        last_position_seconds: 37.5,
        last_played_at: expect.any(String)
      });
    }
    expect(result.current.audioItems[0]).toEqual(items[0]);
  });

  it("honors clear confirmation and resets playback state", async () => {
    const items = [audio(1), audio(2)];
    mocks.confirm.mockResolvedValueOnce(false).mockResolvedValueOnce(true);
    const { result } = renderHook(() => useQueueHarness(items));
    await act(async () => result.current.playAudio(items[0], items));

    await act(async () => result.current.clearQueue());
    expect(result.current.playbackQueue).toHaveLength(2);

    await act(async () => result.current.clearQueue());
    expect(result.current.playbackQueue).toEqual([]);
    expect(result.current.playing).toBeNull();
    expect(result.current.playingIndex).toBe(-1);
    expect(mocks.notify).toHaveBeenLastCalledWith("queue.cleared", "info");
  });

  it("removes a deleted current item and clears its selection", async () => {
    const items = [audio(1), audio(2), audio(3)];
    const { result } = renderHook(() => useQueueHarness(items));
    await act(async () => result.current.playAudio(items[2], items));

    act(() => result.current.handleAudioDeleted(3));

    expect(result.current.playbackQueue.map((item) => item.id)).toEqual([1, 2]);
    expect(result.current.playing?.id).toBe(2);
    expect(result.current.playingIndex).toBe(1);
    expect(result.current.selected).toBeNull();
  });
});
