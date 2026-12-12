import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { DialogProvider } from "../components/dialog/UnifiedDialog";
import "../i18n";
import type { AudioItem, PaginatedAudioItems, Playlist, PlaylistDetail } from "../types";

const apiMocks = vi.hoisted(() => ({
  health: vi.fn(),
  ensureAuthToken: vi.fn(),
  listTags: vi.fn(),
  listPlaylists: vi.fn(),
  listLibraryRoots: vi.fn(),
  listSavedViews: vi.fn(),
  listAudioItems: vi.fn(),
  taskStatuses: vi.fn(),
  listPlaylistItems: vi.fn(),
  getPlaylist: vi.fn(),
  reorderPlaylistItems: vi.fn()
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
    apiMocks.reorderPlaylistItems.mockResolvedValue({ ok: true, count: 0 });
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

  it("does not let an old playlist detail replace the current reorder source", async () => {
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
    const pendingA = deferred<PlaylistDetail>();
    const detail = (playlist: Playlist, items: AudioItem[]): PlaylistDetail => ({
      playlist,
      items: items.map((item, index) => ({
        playlist_item: {
          id: item.playlist_item_id!,
          playlist_id: playlist.id,
          audio_id: item.id,
          order_index: index,
          created_at: "2026-08-25T00:00:00Z"
        },
        audio: item
      }))
    });

    apiMocks.listPlaylists.mockResolvedValue([playlistA, playlistB]);
    apiMocks.listPlaylistItems.mockImplementation((id: number) => Promise.resolve({
      items: id === playlistA.id ? [a1, a2] : [b1, b2],
      total: 2,
      has_more: false,
      facets: { tags: [], roots: [] }
    }));
    apiMocks.getPlaylist.mockImplementation((id: number) =>
      id === playlistA.id ? pendingA.promise : Promise.resolve(detail(playlistB, [b1, b2]))
    );
    apiMocks.reorderPlaylistItems.mockResolvedValue({ ok: true, count: 2 });

    const { result } = renderHook(() => useLibraryController(), { wrapper });
    await waitFor(() => expect(result.current.initialized).toBe(true));

    act(() => result.current.openPlaylist(playlistA));
    await waitFor(() => expect(apiMocks.getPlaylist).toHaveBeenCalledWith(
      playlistA.id,
      { include_disabled_roots: true }
    ));

    act(() => result.current.openPlaylist(playlistB));
    await waitFor(() => expect(result.current.audioItems).toEqual([b1, b2]));

    await act(async () => {
      pendingA.resolve(detail(playlistA, [a1, a2]));
      await pendingA.promise;
    });

    await act(async () => {
      await result.current.movePlaylistItem(b1, "down");
    });
    expect(apiMocks.reorderPlaylistItems).toHaveBeenCalledWith(
      playlistB.id,
      [202, 201]
    );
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
