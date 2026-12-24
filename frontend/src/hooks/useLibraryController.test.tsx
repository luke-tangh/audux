import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { DialogProvider } from "../components/dialog/UnifiedDialog";
import "../i18n";
import type { AudioItem, PaginatedAudioItems, Playlist } from "../types";

const apiMocks = vi.hoisted(() => ({
  health: vi.fn(),
  ensureAuthToken: vi.fn(),
  listTags: vi.fn(),
  listPlaylists: vi.fn(),
  listLibraryRoots: vi.fn(),
  listSavedViews: vi.fn(),
  updateSavedView: vi.fn(),
  listAudioItems: vi.fn(),
  taskStatuses: vi.fn(),
  resolvePlaybackQueue: vi.fn(),
  previewBatch: vi.fn(),
  listPlaylistItems: vi.fn(),
  getPlaylist: vi.fn(),
  movePlaylistItem: vi.fn()
}));

vi.mock("../api", () => ({ api: apiMocks }));

import { useLibraryController } from "./useLibraryController";

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((next) => {
    resolve = next;
  });
  return { promise, resolve };
}

function audioItem(id: number, title: string): AudioItem {
  return {
    id,
    media_version: "fixture", cover_revision: "cover",
    file_path: `/library/${id}.mp3`,
    file_name: `${id}.mp3`,
    title_user: title,
    transcript_status: "none",
    ai_status: "none",
    play_count: 0,
    last_position_seconds: 0,
    is_favorite: false,
    is_missing: false,
    created_at: "2026-08-25T00:00:00Z",
    updated_at: "2026-08-25T00:00:00Z"
  };
}

function wrapper({ children }: { children: ReactNode }) {
  return <DialogProvider>{children}</DialogProvider>;
}

describe("useLibraryController", () => {
  beforeEach(() => {
    for (const mock of Object.values(apiMocks)) mock.mockReset();
    apiMocks.resolvePlaybackQueue.mockResolvedValue({ items: [], skipped: [] });
    apiMocks.health.mockResolvedValue({ status: "ok" });
    apiMocks.ensureAuthToken.mockResolvedValue("token");
    apiMocks.listTags.mockResolvedValue([]);
    apiMocks.listPlaylists.mockResolvedValue([]);
    apiMocks.listLibraryRoots.mockResolvedValue([]);
    apiMocks.listSavedViews.mockResolvedValue([]);
    apiMocks.listAudioItems.mockResolvedValue({
      items: [],
      total: 0,
      has_more: false,
      facets: { tags: [], roots: [] }
    });
    apiMocks.listPlaylistItems.mockResolvedValue({
      items: [],
      total: 0,
      has_more: false,
      facets: { tags: [], roots: [] }
    });
    apiMocks.movePlaylistItem.mockResolvedValue({ ok: true, count: 0 });
  });

  it("retains the applied filter revision and draft until the user explicitly reloads a view", async () => {
    const query = {
      schema_version: 1, view: "library", q: "first", transcript_filter: "all",
      missing_filter: "all", sort: "updated_desc", display_mode: "list"
    };
    const view = { id: 4, query_revision: "first", name: "View", invalid_references: [], query };
    const changed = { ...view, query_revision: "second", query: { ...query, q: "second" } };
    apiMocks.listSavedViews.mockResolvedValueOnce([view]).mockResolvedValue([changed]);
    apiMocks.updateSavedView.mockRejectedValue(Object.assign(new Error("Conflict"), { status: 409 }));
    const { result } = renderHook(() => useLibraryController(), { wrapper });
    await waitFor(() => expect(result.current.savedViews).toHaveLength(1));
    act(() => result.current.applySavedView(result.current.savedViews[0]));
    act(() => result.current.setQ("draft"));
    for (let attempt = 0; attempt < 2; attempt++) {
      await act(async () => result.current.updateActiveSavedView());
      expect(apiMocks.updateSavedView).toHaveBeenLastCalledWith(4, {
        query: expect.objectContaining({ q: "draft" }), expected_query_revision: "first"
      });
      expect(result.current.savedViews[0].query_revision).toBe("second");
      expect(result.current.q).toBe("draft");
    }
    act(() => result.current.applySavedView(result.current.savedViews[0]));
    expect(result.current.q).toBe("second");
    act(() => result.current.setQ("new draft"));
    await act(async () => result.current.updateActiveSavedView());
    expect(apiMocks.updateSavedView).toHaveBeenLastCalledWith(4, {
      query: expect.objectContaining({ q: "new draft" }), expected_query_revision: "second"
    });
  });

  it("keeps an inspected recording through filtering and playback changes", async () => {
    const items = [audioItem(1, "A"), audioItem(2, "B")];
    apiMocks.listAudioItems.mockResolvedValueOnce({ items, total: 2, has_more: false });
    const { result } = renderHook(() => useLibraryController(), { wrapper });
    await waitFor(() => expect(result.current.audioItems).toHaveLength(2));
    act(() => result.current.setSelected(items[0]));
    await act(async () => result.current.playAudio(items[0], items));
    act(() => result.current.playNext());
    expect(result.current.selected?.id).toBe(1);
    act(() => result.current.setQ("absent"));
    await waitFor(() => expect(result.current.audioItems).toHaveLength(0));
    expect(result.current.selected?.id).toBe(1);
  });

  it("restarts pagination after an order change with the same members", async () => {
    const [a, b] = [audioItem(1, "A"), audioItem(2, "B")];
    const page = { total: 2, result_revision: "same", has_more: true };
    apiMocks.listAudioItems
      .mockResolvedValueOnce({ ...page, items: [a], page_revision: "old" })
      .mockResolvedValueOnce({ ...page, items: [a], page_revision: "new", has_more: false })
      .mockResolvedValueOnce({ ...page, items: [b, a], page_revision: "new", has_more: false });
    const { result } = renderHook(() => useLibraryController(), { wrapper });
    await waitFor(() => expect(result.current.audioItems).toEqual([a]));
    await act(async () => result.current.loadMoreAudioItems());
    await waitFor(() => expect(result.current.audioItems).toEqual([b, a]));
  });

  it("still loads the library if playlist navigation fails", async () => {
    const item = audioItem(1, "Available");
    apiMocks.listPlaylists.mockRejectedValueOnce(new Error("Navigation unavailable"));
    apiMocks.listAudioItems.mockResolvedValueOnce({ items: [item], total: 1, has_more: false });
    const { result } = renderHook(() => useLibraryController(), { wrapper });
    await waitFor(() => expect(result.current.audioItems).toEqual([item]));
  });

  it("refreshes the list for a new query without reloading navigation data", async () => {
    const { result } = renderHook(() => useLibraryController(), { wrapper });

    await waitFor(() => expect(apiMocks.listAudioItems).toHaveBeenCalledTimes(1));
    expect(apiMocks.listTags).toHaveBeenCalledTimes(1);
    expect(apiMocks.listPlaylists).toHaveBeenCalledTimes(1);
    expect(apiMocks.listLibraryRoots).toHaveBeenCalledTimes(1);
    expect(apiMocks.listSavedViews).toHaveBeenCalledTimes(1);

    act(() => result.current.setQ("focus"));

    await waitFor(() => expect(apiMocks.listAudioItems).toHaveBeenCalledTimes(2), {
      timeout: 1500
    });
    expect(apiMocks.listAudioItems).toHaveBeenLastCalledWith(
      expect.objectContaining({ q: "focus", limit: 120, offset: 0 })
    );
    expect(apiMocks.listTags).toHaveBeenCalledTimes(1);
    expect(apiMocks.listPlaylists).toHaveBeenCalledTimes(1);
    expect(apiMocks.listLibraryRoots).toHaveBeenCalledTimes(1);
    expect(apiMocks.listSavedViews).toHaveBeenCalledTimes(1);
  });

  it("identifies rows added, removed or replaced after a stale preview", async () => {
    apiMocks.listAudioItems.mockResolvedValueOnce({
      items: [audioItem(1, "first"), audioItem(2, "second")],
      result_revision: "initial", total: 2, has_more: false
    }).mockResolvedValueOnce({
      items: [{ ...audioItem(1, "replacement"), media_version: "new" }, audioItem(3, "third")],
      result_revision: "changed", total: 2, has_more: false
    });
    apiMocks.previewBatch.mockRejectedValueOnce(Object.assign(new Error("Refresh"), {
      code: "batch.results_changed"
    }));
    const { result } = renderHook(() => useLibraryController(), { wrapper });
    await waitFor(() => expect(result.current.batchReady).toBe(true));
    await act(async () => result.current.batchTranscribeCurrentList());
    await waitFor(() => expect(result.current.audioItems[1]?.id).toBe(3));
    const messages = result.current.toasts.map(toast => toast.message).join(" ");
    expect(messages).toContain("#1 · replacement");
    expect(messages).toContain("#2 · second");
    expect(messages).toContain("#3 · third");
    expect(apiMocks.previewBatch).toHaveBeenCalledTimes(1);
  });

  it("disables batch actions throughout debounce and a delayed replacement page", async () => {
    const delayed = deferred<PaginatedAudioItems>();
    apiMocks.listAudioItems.mockResolvedValueOnce({
      items: [audioItem(1, "first")], result_revision: "first", total: 1, has_more: false
    }).mockImplementationOnce(() => delayed.promise);
    const { result } = renderHook(() => useLibraryController(), { wrapper });
    await waitFor(() => expect(result.current.batchReady).toBe(true));
    act(() => result.current.setQ("changed"));
    expect(result.current.batchReady).toBe(false);
    await waitFor(() => expect(apiMocks.listAudioItems).toHaveBeenCalledTimes(2));
    expect(result.current.audioItems[0].id).toBe(1);
    expect(result.current.batchReady).toBe(false);
    await act(async () => {
      delayed.resolve({
        items: [audioItem(2, "changed")], page_revision: "second", result_revision: "second", total: 1,
        limit: 120, offset: 0, has_more: false
      });
      await delayed.promise;
    });
    expect(result.current.audioItems[0].id).toBe(2);
    expect(result.current.batchReady).toBe(true);
  });

  it("discards an outdated load-more response after the query changes", async () => {
    const first = audioItem(1, "First page");
    const stale = audioItem(2, "Stale second page");
    const current = audioItem(3, "Current query");
    const pendingPage = deferred<PaginatedAudioItems>();

    apiMocks.listAudioItems
      .mockResolvedValueOnce({
        items: [first],
        total: 2,
        has_more: true,
        facets: { tags: [], roots: [] }
      })
      .mockImplementationOnce(() => pendingPage.promise)
      .mockResolvedValueOnce({
        items: [current],
        total: 1,
        has_more: false,
        facets: { tags: [], roots: [] }
      });

    const { result } = renderHook(() => useLibraryController(), { wrapper });
    await waitFor(() => expect(result.current.audioItems).toEqual([first]));

    act(() => {
      void result.current.loadMoreAudioItems();
    });
    await waitFor(() => expect(apiMocks.listAudioItems).toHaveBeenCalledTimes(2));

    act(() => result.current.setQ("current"));
    await waitFor(() => expect(result.current.audioItems).toEqual([current]), {
      timeout: 1500
    });

    await act(async () => {
      pendingPage.resolve({
        page_revision: "old", result_revision: "old",
        items: [stale],
        total: 2,
        limit: 120,
        offset: 1,
        has_more: false,
        facets: { tags: [], roots: [] }
      });
      await pendingPage.promise;
    });

    expect(result.current.audioItems).toEqual([current]);
    expect(result.current.audioTotal).toBe(1);
    expect(result.current.loadingMore).toBe(false);
  });

  it("ignores late playlist pages and moves a single member without requesting the full playlist", async () => {
    const playlistA: Playlist = {
      id: 10,
      name: "Playlist A",
      kind: "manual",
      created_at: "2026-08-25T00:00:00Z",
      updated_at: "2026-08-25T00:00:00Z"
    };
    const playlistB: Playlist = { ...playlistA, id: 20, name: "Playlist B" };
    const a1 = { ...audioItem(11, "A1"), playlist_item_id: 101 };
    const a2 = { ...audioItem(12, "A2"), playlist_item_id: 102 };
    const b1 = { ...audioItem(21, "B1"), playlist_item_id: 201 };
    const b2 = { ...audioItem(22, "B2"), playlist_item_id: 202 };
    const pendingA = deferred<PaginatedAudioItems>();
    apiMocks.listPlaylists.mockResolvedValue([playlistA, playlistB]);
    apiMocks.listPlaylistItems.mockImplementation((id: number) =>
      id === playlistA.id ? pendingA.promise : Promise.resolve({
        items: [b1, b2], total: 1000, has_more: true
      })
    );

    const { result } = renderHook(() => useLibraryController(), { wrapper });
    await waitFor(() => expect(result.current.initialized).toBe(true));

    act(() => result.current.openPlaylist(playlistA));
    await waitFor(() => expect(apiMocks.listPlaylistItems).toHaveBeenCalledWith(
      playlistA.id, expect.objectContaining({ offset: 0 })
    ));

    act(() => result.current.openPlaylist(playlistB));
    await waitFor(() => expect(result.current.audioItems).toEqual([b1, b2]));

    await act(async () => {
      pendingA.resolve({ page_revision: "playlist-a", result_revision: "playlist-a", items: [a1, a2], total: 2, offset: 0, limit: 120, has_more: false });
      await pendingA.promise;
    });

    await act(async () => {
      await result.current.movePlaylistItem(b1, "down");
    });
    expect(apiMocks.getPlaylist).not.toHaveBeenCalled();
    expect(apiMocks.movePlaylistItem).toHaveBeenCalledWith(playlistB.id, 201, { direction: "down" });
  });

  it("polls only busy ids and keeps the second page and inspector on completion", async () => {
    vi.useFakeTimers();
    try {
      const all = Array.from({ length: 121 }, (_, i) => audioItem(i + 1, "Demo"));
      all[0].transcript_status = "pending";
      apiMocks.listAudioItems.mockImplementation(({ offset, limit }) => Promise.resolve({
        items: all.slice(offset, offset + limit), total: all.length, has_more: offset + limit < all.length
      }));
      apiMocks.taskStatuses.mockResolvedValueOnce([all[0]]);
      const { result, unmount } = renderHook(() => useLibraryController(), { wrapper });
      await act(async () => { await vi.advanceTimersByTimeAsync(0); });
      expect(result.current.audioItems).toHaveLength(120);
      await act(async () => result.current.loadMoreAudioItems());
      act(() => result.current.setSelected(all[120]));

      await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
      expect(apiMocks.taskStatuses).toHaveBeenCalledWith([1]);
      expect(apiMocks.listAudioItems).toHaveBeenCalledTimes(2);

      apiMocks.taskStatuses.mockResolvedValueOnce([
        { id: 1, transcript_status: "running", ai_status: "none" }
      ]);
      await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
      expect(result.current.audioItems[0].transcript_status).toBe("running");
      expect(apiMocks.listAudioItems).toHaveBeenCalledTimes(2);
      expect(apiMocks.listLibraryRoots).toHaveBeenCalledTimes(1);

      all[0] = { ...all[0], transcript_status: "done" };
      apiMocks.taskStatuses.mockResolvedValueOnce([all[0]]);
      await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
      expect(result.current.audioItems[0].transcript_status).toBe("done");
      expect(result.current.audioItems).toHaveLength(121);
      expect(result.current.selected?.id).toBe(121);
      expect(apiMocks.listAudioItems).toHaveBeenLastCalledWith(
        expect.objectContaining({ limit: 121, offset: 0 })
      );
      unmount();
    } finally {
      vi.useRealTimers();
    }
  });

  it("refreshes beyond the server page cap without resetting pagination", async () => {
    const all = Array.from({ length: 620 }, (_, i) => audioItem(i + 1, "Demo"));
    apiMocks.listAudioItems.mockImplementation(({ offset, limit }) => Promise.resolve({
      items: all.slice(offset, offset + limit), total: all.length, has_more: offset + limit < all.length
    }));
    const { result } = renderHook(() => useLibraryController(), { wrapper });
    await waitFor(() => expect(result.current.initialized).toBe(true));
    for (let i = 0; i < 4; i++) {
      await act(async () => result.current.loadMoreAudioItems());
    }
    expect(result.current.audioItems).toHaveLength(600);
    act(() => result.current.refresh());
    await waitFor(() => expect(apiMocks.listAudioItems).toHaveBeenCalledTimes(7));
    expect(apiMocks.listAudioItems).toHaveBeenLastCalledWith(
      expect.objectContaining({ limit: 100, offset: 500 })
    );
    expect(result.current.audioItems).toHaveLength(600);
    await act(async () => result.current.loadMoreAudioItems());
    expect(result.current.audioItems).toEqual(all);
  });

  it("refreshes navigation after the first import", async () => {
    const { result } = renderHook(() => useLibraryController(), { wrapper });
    await waitFor(() => expect(result.current.initialized).toBe(true));
    apiMocks.listLibraryRoots.mockResolvedValue([{ id: 1, path: "/library" }]);
    act(() => result.current.refresh());
    await waitFor(() => expect(result.current.roots).toHaveLength(1));
    expect(apiMocks.listLibraryRoots).toHaveBeenCalledTimes(2);
    expect(apiMocks.listAudioItems).toHaveBeenCalledTimes(2);
  });
});
