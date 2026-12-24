import { useEffect, useRef, useState } from "react";
import { api } from "../../api";
import { toErrorMessage } from "../../i18n/errors";
import i18n from "../../i18n";
import { displayTitle, type AudioItem, type PaginatedAudioItems } from "../../types";
import { useBackendReady } from "../useBackendReady";
import type { ToastType } from "../useToast";
import { isAudioListView } from "./filters";
import type { useLibraryQuery } from "./useLibraryQuery";
import type { useNavigationData } from "./useNavigationData";
import { useTaskUpdates } from "./useTaskUpdates";

const AUDIO_PAGE_LIMIT = 120;
const MAX_PAGE_LIMIT = 500;

// Compare only loaded rows. Items outside this range can move into it when sorted.
function describeVisibleChanges(previous: AudioItem[], current: AudioItem[]) {
  const before = new Map(previous.map(item => [item.id, item]));
  const after = new Map(current.map(item => [item.id, item]));
  const groups: [string, AudioItem[]][] = [
    ["batch.visibleRemoved", [...before.values()].filter(item => !after.has(item.id))],
    ["batch.visibleAdded", [...after.values()].filter(item => !before.has(item.id))],
    ["batch.visibleReplaced", [...after.values()].filter(item =>
      before.has(item.id) && before.get(item.id)?.media_version !== item.media_version
    )]
  ];
  return groups.filter(([, rows]) => rows.length).map(([key, rows]) => {
    const examples = rows.slice(0, 2).map(item =>
      "#" + item.id + " · " + displayTitle(item).replace(/\s+/g, " ").slice(0, 32)
    );
    return i18n.t(key, { count: rows.length, examples: examples.join(", ") });
  }).join(" ");
}

export function useAudioPages(
  query: ReturnType<typeof useLibraryQuery>,
  navigation: ReturnType<typeof useNavigationData>,
  notify: (message: string, type?: ToastType) => void
) {
  const { view, queryKey, selectedPlaylistId } = query;
  const { ensureBackendReady, resetBackendReady } = useBackendReady();
  const [audioItems, setAudioItems] = useState<AudioItem[]>([]);
  const [resultRevision, setResultRevision] = useState<string | null>(null);
  const pageRevision = useRef<string | null>(null);
  const [audioTotal, setAudioTotal] = useState(0);
  const [audioHasMore, setAudioHasMore] = useState(false);
  const [searchLimited, setSearchLimited] = useState(false);
  const [searchLimit, setSearchLimit] = useState<number | null>(null);
  const [facets, setFacets] = useState<NonNullable<
    PaginatedAudioItems["facets"]
  >>({ tags: [], roots: [] });
  const [selected, setSelected] = useState<AudioItem | null>(null);

  const [smartPlaylistRefreshedAt, setSmartPlaylistRefreshedAt] = useState<string | null>(null);
  const [refreshToken, setRefreshToken] = useState(0);
  const [playbackQueueValidationToken, setPlaybackQueueValidationToken] = useState(0);

  const [loading, setLoading] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [initialized, setInitialized] = useState(false);
  const [startupState, setStartupState] = useState<"starting" | "ready" | "error">("starting");
  const [startupError, setStartupError] = useState("");

  const loadSeqRef = useRef(0);
  const hasLoadedListRef = useRef(false);
  const startupReadyRef = useRef(false);
  const loadedQuery = useRef<string | null>(null);
  const compareAfterRefresh = useRef<string | null>(null);
  const loadInFlightRef = useRef(false);
  const loadMoreInFlightRef = useRef(false);

  function refresh() {
    navigation.invalidateNavigation();
    setRefreshToken((value) => value + 1);
  }

  function refreshBatchResults(reportChanges = false) {
    if (reportChanges) compareAfterRefresh.current = queryKey;
    refresh();
  }

  function retryStartup() {
    resetBackendReady();
    startupReadyRef.current = false;
    setStartupState("starting");
    setStartupError("");
    setInitialized(false);
    refresh();
  }

  function fetchPage(offset: number, limit: number) {
    return view === "playlist" && selectedPlaylistId
      ? api.listPlaylistItems(selectedPlaylistId, {
          ...query.currentPlaylistListParams(), limit, offset
        })
      : api.listAudioItems({ ...query.currentAudioListParams(), limit, offset });
  }

  function applyPage(page: PaginatedAudioItems, items: AudioItem[], append: boolean) {
    setAudioItems((previous) => append ? [...previous, ...items] : items);
    setResultRevision(page.result_revision);
    pageRevision.current = page.page_revision;
    setAudioTotal(page.total);
    setAudioHasMore(page.has_more);
    setSearchLimited(Boolean(page.search_limited));
    setSearchLimit(page.search_limit ?? null);
    if (page.facets || !append) setFacets(page.facets ?? { tags: [], roots: [] });
    if (page.playlist_kind === "smart" || !append) {
      setSmartPlaylistRefreshedAt(page.refreshed_at ?? null);
    }
  }

  async function load() {
    const sequence = ++loadSeqRef.current;
    loadMoreInFlightRef.current = false;
    loadInFlightRef.current = true;
    setLoadingMore(false);
    const isListView = isAudioListView(view);
    setRefreshing(isListView && hasLoadedListRef.current);
    setLoading(isListView && !hasLoadedListRef.current);
    setLoadError("");

    try {
      await ensureBackendReady();
      if (sequence !== loadSeqRef.current) return;
      startupReadyRef.current = true;
      setStartupState("ready");
      setStartupError("");
      try {
        await navigation.ensureNavigation();
      } catch (error) {
        if (sequence !== loadSeqRef.current) return;
        notify(toErrorMessage(error), "error");
      }
      if (sequence !== loadSeqRef.current) return;
      setPlaybackQueueValidationToken((value) => value + 1);

      if (!isListView || (view === "playlist" && !selectedPlaylistId)) {
        hasLoadedListRef.current = false;
        loadedQuery.current = null;
        applyPage({ page_revision: "", result_revision: "", total: 0, limit: AUDIO_PAGE_LIMIT, offset: 0, has_more: false, items: [] }, [], false);
        return;
      }

      // Keep the entire loaded range on a refresh, respecting the server's page cap.
      const sameQuery = loadedQuery.current === queryKey;
      const target = sameQuery ? Math.max(AUDIO_PAGE_LIMIT, audioItems.length) : AUDIO_PAGE_LIMIT;
      const items: AudioItem[] = [];
      let page: PaginatedAudioItems;
      let previousPage: PaginatedAudioItems | undefined;
      do {
        page = await fetchPage(items.length, Math.min(MAX_PAGE_LIMIT, target - items.length));
        if (sequence !== loadSeqRef.current) return;
        if (previousPage && (page.result_revision !== previousPage.result_revision ||
            page.page_revision !== previousPage.page_revision)) {
          // Never combine pages from different membership snapshots.
          items.length = 0;
          page = await fetchPage(0, AUDIO_PAGE_LIMIT);
          if (sequence !== loadSeqRef.current) return;
          items.push(...page.items);
          break;
        }
        previousPage = page;
        items.push(...page.items);
      } while (page.has_more && page.items.length === MAX_PAGE_LIMIT && items.length < target);

      if (sameQuery && compareAfterRefresh.current === queryKey) {
        const changes = describeVisibleChanges(audioItems, items);
        if (changes) notify(changes, "error");
      }
      compareAfterRefresh.current = null;
      applyPage(page, items, false);
      loadedQuery.current = queryKey;
      hasLoadedListRef.current = true;
      setSelected((previous) => {
        if (!previous) return null;
        // Filtering only changes the list. The inspector owns its draft until closed.
        return items.find(item => item.id === previous.id &&
          (!previous.playlist_item_id || item.playlist_item_id === previous.playlist_item_id)) ?? previous;
      });
    } catch (err) {
      if (sequence !== loadSeqRef.current) return;
      const message = toErrorMessage(err);
      setLoadError(message);
      if (!startupReadyRef.current) {
        setStartupState("error");
        setStartupError(message);
      }
      notify(message, "error");
    } finally {
      if (sequence === loadSeqRef.current) {
        loadInFlightRef.current = false;
        setLoading(false);
        setRefreshing(false);
        setInitialized(true);
      }
    }
  }

  async function loadMoreAudioItems() {
    if (loadInFlightRef.current || loadMoreInFlightRef.current ||
        loadedQuery.current !== queryKey || !audioHasMore) return;

    const sequence = loadSeqRef.current;
    loadMoreInFlightRef.current = true;
    setLoadingMore(true);
    try {
      const page = await fetchPage(audioItems.length, AUDIO_PAGE_LIMIT);
      if (sequence !== loadSeqRef.current) return;
      if (page.result_revision !== resultRevision || page.page_revision !== pageRevision.current) {
        setResultRevision(null);
        refresh();
        return;
      }
      applyPage(page, page.items, true);
    } catch (err) {
      if (sequence === loadSeqRef.current) notify(toErrorMessage(err), "error");
    } finally {
      if (sequence === loadSeqRef.current) {
        loadMoreInFlightRef.current = false;
        setLoadingMore(false);
      }
    }
  }

  useEffect(() => {
    void load();
    return () => {
      loadSeqRef.current++;
      // These views can write tags and playlists without the list being mounted.
      if (view === "agent" || view === "organization") navigation.invalidateNavigation();
    };
  }, [queryKey, refreshToken]);

  const sequence = loadSeqRef.current;
  useTaskUpdates(
    isAudioListView(view), audioItems, selected,
    () => sequence === loadSeqRef.current && !loadInFlightRef.current && !loadMoreInFlightRef.current,
    (updates, resultsChanged) => {
      const merge = (item: AudioItem) => {
        const status = updates.get(item.id);
        return status ? { ...item, ...status } : item;
      };
      setSelected((item) => item ? merge(item) : null);
      // Only terminal states can change search membership, facets and metadata.
      // Keep polling until a successful refresh replaces the busy rows.
      if (resultsChanged) {
        refresh();
      } else {
        setAudioItems((items) => items.map(merge));
      }
    }
  );

  return {
    audioItems, setAudioItems, audioTotal, setAudioTotal, audioHasMore,
    batchRevision: loadedQuery.current === queryKey && query.q === query.debouncedQ &&
      !loading && !refreshing && !loadingMore && !loadError ? resultRevision : null,
    searchLimited, searchLimit, facets, selected, setSelected,
    smartPlaylistRefreshedAt, setSmartPlaylistRefreshedAt,
    playbackQueueValidationToken, ensureBackendReady, loading, refreshing, loadingMore,
    loadError, initialized, startupState, startupError, refresh, refreshBatchResults, retryStartup, loadMoreAudioItems
  };
}
