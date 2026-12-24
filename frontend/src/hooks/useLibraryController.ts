import { useEffect } from "react";
import { api } from "../api";
import type { Playlist, SavedView } from "../types";
import { useDialog } from "../components/dialog/UnifiedDialog";
import { useToast } from "./useToast";
import { describeSmartPlaylistRules, listCopyForView } from "./library/filters";
import { useAudioPages } from "./library/useAudioPages";
import { useLibraryQuery } from "./library/useLibraryQuery";
import { useBatchTasks } from "./library/useBatchTasks";
import { useBatchOrganization } from "./library/useBatchOrganization";
import { useNavigationData } from "./library/useNavigationData";
import { usePlaybackQueue } from "./library/usePlaybackQueue";
import { usePlaylistActions } from "./library/usePlaylistActions";
import { useAudioSelection } from "./library/useAudioSelection";
import { useSavedViewController } from "./library/useSavedViewController";
import { useTranslation } from "react-i18next";
import { formatDateTime } from "../i18n/format";
import { toErrorMessage } from "../i18n/errors";
export type { MissingFilter, TranscriptFilter, ViewMode } from "./library/types";

export function useLibraryController() {
  const { t, i18n } = useTranslation();
  const dialog = useDialog();
  const { toasts, notify, closeToast } = useToast();
  const query = useLibraryQuery();
  const {
    view, setView, queryKey, hasActiveFilter, clearFilters,
    q, setQ, debouncedQ, selectedTag, setSelectedTag, setTagFilterState,
    includedTagIds, setIncludedTagIds, excludedTagIds, setExcludedTagIds,
    tagMode, setTagMode, selectedLibraryRootId, setSelectedLibraryRootId,
    selectedPlaylistId, setSelectedPlaylistId, hasTranscriptFilter, setHasTranscriptFilter,
    missingFilter, setMissingFilter, sortMode, setSortMode,
    currentAudioListParams, currentPlaylistListParams
  } = query;
  const navigation = useNavigationData();
  const { tags, playlists, roots, savedViews, navigationReady, loadNavigation } = navigation;
  const {
    audioItems, setAudioItems, audioTotal, setAudioTotal, audioHasMore,
    searchLimited, searchLimit, facets, selected, setSelected,
    smartPlaylistRefreshedAt, setSmartPlaylistRefreshedAt,
    batchRevision, playbackQueueValidationToken, ensureBackendReady, loading, refreshing, loadingMore,
    loadError, initialized, startupState, startupError, refresh, refreshBatchResults, retryStartup, loadMoreAudioItems
  } = useAudioPages(query, navigation, notify);
  const selection = useAudioSelection({ items: audioItems, notify });
  const activePlaylist = playlists.find((playlist) => playlist.id === selectedPlaylistId);
  const isSmartPlaylist = activePlaylist?.kind === "smart";
  const manualPlaylists = playlists.filter((playlist) => playlist.kind !== "smart");

  useEffect(() => {
    if (view !== "agent" && view !== "organization") selection.reset();
  }, [queryKey]);

  const savedViewController = useSavedViewController({
    ...query,
    tags,
    savedViews,
    loadNavigation,
    notify
  });
  const {
    activeSavedView,
    activeSavedViewId,
    deactivate: deactivateSavedView
  } = savedViewController;

  function openSettings() {
    setView("settings");
    setSelectedTag(undefined);
    setSelectedLibraryRootId(undefined);
    setSelectedPlaylistId(null);
    deactivateSavedView();
  }

  const playback = usePlaybackQueue({
    audioItems,
    setAudioItems,
    setSelected,
    ensureBackendReady,
    validationToken: playbackQueueValidationToken,
    notify
  });

  const batchTasks = useBatchTasks({
    batchRevision, queryKey,
    view,
    activeSavedViewId,
    selectedPlaylistId,
    searchLimited,
    searchLimit,
    debouncedQ,
    ensureBackendReady,
    buildAudioListParams: currentAudioListParams,
    buildPlaylistListParams: currentPlaylistListParams,
    notify,
    refresh: refreshBatchResults
  });

  const batchOrganization = useBatchOrganization({
    mediaVersions: selection.versions,
    selectedAudioIds: Array.from(selection.selectedAudioIds),
    tags,
    playlists: manualPlaylists,
    clearSelection: selection.clear,
    refresh,
    notify
  });

  const playlistActions = usePlaylistActions({
    selectedPlaylistId,
    setAudioItems,
    setAudioTotal,
    notify,
    refresh
  });

  function handleAudioDeleted(audioId: number) {
    playback.handleAudioDeleted(audioId);
    selection.remove(audioId);
    refresh();
  }

  const defaultListCopy = listCopyForView(
    view,
    playlists,
    selectedPlaylistId,
    t
  );

  const smartPlaylistSubtitle = isSmartPlaylist && activePlaylist
    ? t("smartPlaylists.subtitle", {
        count: audioTotal,
        rules: describeSmartPlaylistRules(activePlaylist, t),
        refreshed: smartPlaylistRefreshedAt || activePlaylist.last_refreshed_at
          ? formatDateTime(
              smartPlaylistRefreshedAt || activePlaylist.last_refreshed_at || undefined,
              i18n.resolvedLanguage || i18n.language
            )
          : t("smartPlaylists.neverRefreshed")
      })
    : null;
  const listTitle = activeSavedView?.name || defaultListCopy.listTitle;
  const listSubtitle = activeSavedView
    ? t("savedViews.appliedSubtitle")
    : smartPlaylistSubtitle || defaultListCopy.listSubtitle;

  function openPlaylist(playlist: Playlist) {
    deactivateSavedView();
    setView("playlist");
    setSelectedPlaylistId(playlist.id);
    setSelectedTag(undefined);
    setSmartPlaylistRefreshedAt(playlist.last_refreshed_at ?? null);

    if (playlist.kind !== "smart" || !playlist.query) return;
    const invalidReferences = playlist.invalid_references || [];
    setQ(playlist.query.q);
    setSelectedTag(
      invalidReferences.includes("tag") ? undefined : playlist.tag_name || undefined
    );
    setIncludedTagIds(
      invalidReferences.includes("tag") ? [] : playlist.query.tag_ids || []
    );
    setExcludedTagIds(
      invalidReferences.includes("tag") ? [] : playlist.query.excluded_tag_ids || []
    );
    setTagMode(playlist.query.tag_mode || "and");
    setSelectedLibraryRootId(
      invalidReferences.includes("library_root")
        ? undefined
        : playlist.query.library_root_id ?? undefined
    );
    setHasTranscriptFilter(playlist.query.transcript_filter);
    setMissingFilter(playlist.query.missing_filter);
    setSortMode(playlist.query.sort);
  }

  async function createPlaylist(name: string) {
    try {
      await api.createPlaylist(name);
      await loadNavigation();
      notify(t("settings.playlist.created"), "success");
      return true;
    } catch (err) {
      notify(toErrorMessage(err), "error");
      return false;
    }
  }

  async function createSmartPlaylist(savedView: SavedView) {
    if (!savedView.query) {
      notify(t("savedViews.definitionInvalid"), "error");
      return;
    }
    const name = await dialog.prompt({
      title: t("smartPlaylists.createTitle"),
      message: t("smartPlaylists.createMessage", { name: savedView.name }),
      inputLabel: t("smartPlaylists.name"),
      defaultValue: savedView.name,
      required: true,
      confirmLabel: t("smartPlaylists.createConfirm"),
      cancelLabel: t("common.actions.cancel"),
      validate: (value) => (value.trim() ? null : t("savedViews.nameRequired"))
    });
    if (name === null) return;
    try {
      const created = await api.createSmartPlaylist(savedView.id, name.trim());
      await loadNavigation();
      openPlaylist(created);
      notify(t("smartPlaylists.created"), "success");
    } catch (err) {
      notify(toErrorMessage(err), "error");
    }
  }

  return {
    view,
    setView,

    audioItems,
    audioTotal,
    audioHasMore,
    searchLimited,
    searchLimit,
    facets,
    selected,
    setSelected,
    selectionMode: selection.selectionMode,
    selectedAudioIds: selection.selectedAudioIds,
    selectedMediaVersions: selection.versions,

    playing: playback.playing,
    playbackQueue: playback.playbackQueue,
    playingIndex: playback.playingIndex,
    playRequestId: playback.playRequestId,
    playStartSeconds: playback.playStartSeconds,

    q,
    setQ,
    selectedTag,
    setSelectedTag,
    includedTagIds,
    excludedTagIds,
    tagMode,
    setTagMode,
    setTagFilterState,
    selectedLibraryRootId,
    setSelectedLibraryRootId,
    selectedPlaylistId,
    setSelectedPlaylistId,

    hasTranscriptFilter,
    setHasTranscriptFilter,
    missingFilter,
    setMissingFilter,
    sortMode,
    setSortMode,

    tags,
    playlists,
    manualPlaylists,
    roots,
    savedViews,
    activeSavedViewId,
    savedViewDirty: savedViewController.isDirty,
    canSaveView: savedViewController.canSave,
    isSmartPlaylist,

    loading,
    batchReady: Boolean(batchRevision),
    refreshing,
    loadingMore,
    loadError,
    initialized,
    navigationReady,
    startupState,
    startupError,

    listTitle,
    listSubtitle,
    hasActiveFilter,

    toasts,
    notify,
    closeToast,

    refresh,
    retryStartup,
    clearFilters,
    openSettings,
    deactivateSavedView: savedViewController.deactivate,
    applySavedView: savedViewController.apply,
    openPlaylist,
    createPlaylist,
    createSmartPlaylist,
    saveCurrentView: savedViewController.saveCurrent,
    updateActiveSavedView: savedViewController.updateActive,
    renameSavedView: savedViewController.rename,
    copySavedView: savedViewController.copy,
    deleteSavedView: savedViewController.remove,
    moveSavedView: savedViewController.move,
    loadMoreAudioItems,
    enterSelectionMode: selection.enter,
    exitSelectionMode: selection.exit,
    toggleAudioSelection: selection.toggle,
    toggleSelectAllLoaded: selection.toggleAllLoaded,
    clearAudioSelection: selection.clear,

    playQueueIndex: playback.playQueueIndex,
    playAudio: playback.playAudio,
    playAudioAt: playback.playAudioAt,
    playReferencedAudio: playback.playReferencedAudio,
    addToQueue: playback.addToQueue,
    playNextAudio: playback.playNextAudio,
    playPrevious: playback.playPrevious,
    playNext: playback.playNext,
    removeQueueItem: playback.removeQueueItem,
    moveQueueItem: playback.moveQueueItem,
    clearQueue: playback.clearQueue,
    handlePlaybackPositionSaved: playback.handlePlaybackPositionSaved,

    batchTranscribeCurrentList: batchTasks.batchTranscribeCurrentList,
    batchAnalyzeCurrentList: batchTasks.batchAnalyzeCurrentList,
    batchAddTags: batchOrganization.addTags,
    batchRemoveTag: batchOrganization.removeTag,
    batchAddToPlaylist: batchOrganization.addToPlaylist,
    batchSetFavorite: batchOrganization.setFavorite,

    removeFromCurrentPlaylist: playlistActions.removeFromCurrentPlaylist,
    movePlaylistItem: playlistActions.movePlaylistItem,
    movePlaylistItemTo: playlistActions.movePlaylistItemTo,
    handleAudioDeleted
  };
}
