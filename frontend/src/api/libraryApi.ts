import type {
  ActivityFeed,
  AISuggestions,
  AudioDetail,
  AudioItem,
  AudioListQuery,
  LibraryHealthSummary,
  LibraryHealthTask,
  LibraryImportResult,
  LibraryRoot,
  PaginatedAudioItems,
  PlaybackEvent,
  PlaybackQueueResolution,
  Playlist,
  PlaylistDetail,
  PlaylistListQuery,
  SafeRelinkCandidates,
  SafeRelinkPreview,
  SavedView,
  SavedViewQuery,
  ScanTask,
  StatisticsOverview,
  Tag,
  TagMergeResult
} from "../types";
import { operationClient } from "./operations";
import type { PlaylistItemMove, SavedViewMove, SuggestionAcceptance } from "./generated";
import type { ApiContext } from "./context";

type CoverTarget = Pick<AudioItem, "id" | "media_version" | "cover_revision">;

function coverPath(audio: CoverTarget) {
  const query = new URLSearchParams({
    media_version: audio.media_version, expected_cover_revision: audio.cover_revision
  });
  return `/audio-items/${audio.id}/cover?${query}`;
}

function audioListQueryString(params?: AudioListQuery): string {
  const query = new URLSearchParams();
  if (params?.q) query.set("q", params.q);
  if (params?.tag) query.set("tag", params.tag);
  for (const tagId of params?.tag_ids || []) query.append("tag_ids", String(tagId));
  for (const tagId of params?.excluded_tag_ids || []) {
    query.append("excluded_tag_ids", String(tagId));
  }
  if (params?.tag_mode) query.set("tag_mode", params.tag_mode);
  if (params?.library_root_id !== undefined) {
    query.set("library_root_id", String(params.library_root_id));
  }
  if (params?.favorite !== undefined) query.set("favorite", String(params.favorite));
  if (params?.missing !== undefined) query.set("missing", String(params.missing));
  if (params?.has_transcript !== undefined) {
    query.set("has_transcript", String(params.has_transcript));
  }
  if (params?.missing_description !== undefined) {
    query.set("missing_description", String(params.missing_description));
  }
  if (params?.include_disabled_roots !== undefined) {
    query.set("include_disabled_roots", String(params.include_disabled_roots));
  }
  if (params?.ai_status) query.set("ai_status", params.ai_status);
  if (params?.transcript_status) query.set("transcript_status", params.transcript_status);
  if (params?.sort) query.set("sort", params.sort);
  if (params?.limit !== undefined) query.set("limit", String(params.limit));
  if (params?.offset !== undefined) query.set("offset", String(params.offset));
  return query.toString();
}

export function createLibraryApi(context: ApiContext) {
  const { request, appendAccessToken, appendQuery, getApiBase } = context;
  const call = operationClient(request);

  return {
    health: () => request<{ status: string }>("/health"),
    listLibraryRoots: () => request<LibraryRoot[]>("/library-roots"),
    importLibraryRoot: (path: string) => request<LibraryImportResult>("/library-roots/import", {
      method: "POST",
      body: JSON.stringify({ path })
    }),
    listActivities: (limit = 40) => request<ActivityFeed>(`/activities?limit=${limit}`),
    mapArchiveRoot: (id: number, targetId: number) =>
      call("POST /library-roots/{root_id}/map/{target_id}", { path: { root_id: id, target_id: targetId } }),
    updateLibraryRoot: (id: number, payload: { is_enabled?: boolean }) =>
      request<LibraryRoot>(`/library-roots/${id}`, {
        method: "PATCH",
        body: JSON.stringify(payload)
      }),
    deleteLibraryRoot: (id: number) => request<{
      ok: boolean;
      detached_audio_items: number;
      removed_scan_tasks: number;
    }>(`/library-roots/${id}`, { method: "DELETE" }),
    scanLibraryRoot: (id: number) => request<ScanTask>(`/library-roots/${id}/scan`, {
      method: "POST"
    }),
    listScanTasks: (params?: { root_id?: number; limit?: number }) => {
      const query = new URLSearchParams();
      if (params?.root_id !== undefined) query.set("root_id", String(params.root_id));
      if (params?.limit !== undefined) query.set("limit", String(params.limit));
      const suffix = query.toString();
      return request<ScanTask[]>(`/scan-tasks${suffix ? `?${suffix}` : ""}`);
    },
    cancelScanTask: (id: number) => request<ScanTask>(`/scan-tasks/${id}/cancel`, {
      method: "POST"
    }),
    getLibraryHealth: (afterId = 0, duplicateOffset = 0, snapshot?: string) => {
      const query = new URLSearchParams();
      if (afterId) query.set("after_id", String(afterId));
      if (duplicateOffset) query.set("duplicate_offset", String(duplicateOffset));
      if (snapshot) query.set("missing_snapshot", snapshot);
      return request<LibraryHealthSummary>(`/library-health${query.size ? "?" + query : ""}`);
    },
    listLibraryHealthTasks: (limit = 20, detail: "panel" | "status" = "panel") =>
      request<LibraryHealthTask[]>(`/library-health/tasks?limit=${limit}&detail=${detail}`),
    startLibraryHealthCheck: () =>
      request<LibraryHealthTask>("/library-health/checks", { method: "POST" }),
    confirmDuplicateHashes: (audioIds: number[]) =>
      request<LibraryHealthTask>("/library-health/duplicates/confirm", {
        method: "POST",
        body: JSON.stringify({ audio_ids: audioIds })
      }),
    cancelLibraryHealthTask: (id: number) =>
      request<LibraryHealthTask>(`/library-health/tasks/${id}/cancel`, { method: "POST" }),
    retryLibraryHealthTask: (id: number) =>
      request<LibraryHealthTask>(`/library-health/tasks/${id}/retry`, { method: "POST" }),
    findRelinkCandidates: (audioId: number, offset = 0) =>
      request<SafeRelinkCandidates>(`/library-health/audio/${audioId}/relink-candidates?offset=${offset}`),
    previewSafeRelink: (audioId: number, candidatePath: string) =>
      request<SafeRelinkPreview>(`/library-health/audio/${audioId}/relink-preview`, {
        method: "POST",
        body: JSON.stringify({ candidate_path: candidatePath })
      }),
    commitSafeRelink: (
      audioId: number,
      candidatePath: string,
      confirmation: SafeRelinkPreview["confirmation"]
    ) => request<{ preserved: boolean }>(`/library-health/audio/${audioId}/relink`, {
      method: "POST",
      body: JSON.stringify({ candidate_path: candidatePath, ...confirmation })
    }),

    listAudioItems: (params?: AudioListQuery) => {
      const suffix = audioListQueryString(params);
      return request<PaginatedAudioItems>(`/audio-items${suffix ? `?${suffix}` : ""}`);
    },
    getAudioDetail: (id: number) => request<AudioDetail>(`/audio-items/${id}`),
    resolvePlaybackQueue: (audioIds: number[]) =>
      request<PlaybackQueueResolution>("/audio-items/playback-queue/resolve", {
        method: "POST",
        body: JSON.stringify({ audio_ids: audioIds })
      }),
    getAiSuggestions: (id: number) =>
      request<AISuggestions>(`/audio-items/${id}/ai-suggestions`),
    acceptSuggestion: (id: number, body: SuggestionAcceptance) =>
      call("POST /audio-items/{audio_id}/ai-suggestions/accept", { path: { audio_id: id }, body }),
    updateAudio: (id: number, payload: import("./generated").AudioPatch) =>
      request<AudioItem>(`/audio-items/${id}`, {
        method: "PATCH",
        body: JSON.stringify(payload)
      }),
    previewAudioDeletion: (id: number) =>
      call("GET /audio-items/{audio_id}/deletion-preview", { path: { audio_id: id } }),
    deleteAudio: (id: number, mediaVersion: string, expected_revision: string) =>
      call("DELETE /audio-items/{audio_id}", {
        path: { audio_id: id }, body: { media_version: mediaVersion, expected_revision }
      }),
    relocateAudio: (audio: Pick<AudioItem, "id" | "media_version" | "file_path">, filePath: string) =>
      request<AudioItem>(`/audio-items/${audio.id}/relocate`, {
        method: "POST",
        body: JSON.stringify({ file_path: filePath, media_version: audio.media_version, expected_file_path: audio.file_path })
      }),
    uploadCover: (audio: CoverTarget, file: File) => {
      const body = new FormData();
      body.append("file", file);
      return request<AudioItem>(coverPath(audio), { method: "POST", body });
    },
    deleteCover: (audio: CoverTarget) => request<AudioItem>(coverPath(audio), {
      method: "DELETE"
    }),
    coverUrl: (id: number, version?: string | number) => appendAccessToken(
      appendQuery(`${getApiBase()}/audio-items/${id}/cover`, { v: version })
    ),
    audioFileUrl: (id: number, mediaVersion: string) =>
      appendAccessToken(appendQuery(`${getApiBase()}/audio-items/${id}/file`, { media_version: mediaVersion })),
    updatePlaybackPosition: (id: number, last_position_seconds: number, media_version: string) =>
      request<{ ok: boolean }>(`/audio-items/${id}/playback-position`, {
        method: "POST",
        body: JSON.stringify({ last_position_seconds, media_version })
      }),
    startPlaybackEvent: (id: number, startPositionSeconds: number, media_version: string) =>
      request<PlaybackEvent>(`/audio-items/${id}/playback-events`, {
        method: "POST",
        body: JSON.stringify({ start_position_seconds: startPositionSeconds, media_version })
      }),
    updatePlaybackEvent: (
      eventId: number,
      payload: {
        listened_seconds: number;
        end_position_seconds: number;
        completed?: boolean;
        finish?: boolean;
        end_reason?: "paused" | "ended" | "track_change" | "closed";
      }
    ) => request<PlaybackEvent>(`/playback-events/${eventId}`, {
      method: "PATCH",
      body: JSON.stringify(payload)
    }),
    getStatisticsOverview: (days = 30) =>
      request<StatisticsOverview>(`/statistics/overview?days=${days}`),

    listTags: () => request<Tag[]>("/tags"),
    updateTag: (tagId: number, payload: { name: string }) => request<Tag>(`/tags/${tagId}`, {
      method: "PATCH",
      body: JSON.stringify(payload)
    }),
    previewTagDeletion: (tag_id: number) =>
      call("GET /tags/{tag_id}/deletion-preview", { path: { tag_id } }),
    deleteTag: (tag_id: number, expected_revision: string, force = false) =>
      call("DELETE /tags/{tag_id}", { path: { tag_id }, query: { force }, body: { expected_revision } }),
    mergeTag: (source: Tag, target: Tag) =>
      request<TagMergeResult>(`/tags/${source.id}/merge`, {
        method: "POST",
        body: JSON.stringify({ target_tag_id: target.id, expected_source_name: source.name, expected_target_name: target.name })
      }),
    addTags: (
      audio: Pick<AudioItem, "id" | "media_version">,
      tags: string[],
      source: "user" = "user"
    ) => request<Tag[]>(`/audio-items/${audio.id}/tags`, {
      method: "POST",
      body: JSON.stringify({ tags, source, media_version: audio.media_version })
    }),
    removeTag: (audio: Pick<AudioItem, "id" | "media_version">, tagId: number) =>
      request<{ ok: boolean }>(`/audio-items/${audio.id}/tags/${tagId}?media_version=${encodeURIComponent(audio.media_version)}`, {
        method: "DELETE"
      }),

    listPlaylists: () => request<Playlist[]>("/playlists"),
    listSavedViews: () => request<SavedView[]>("/saved-views"),
    createSavedView: (name: string, query: SavedViewQuery) =>
      request<SavedView>("/saved-views", {
        method: "POST",
        body: JSON.stringify({ name, query })
      }),
    updateSavedView: (viewId: number, payload: { name: string; expected_name: string } |
      { query: SavedViewQuery; expected_query_revision: string }) =>
      request<SavedView>(`/saved-views/${viewId}`, {
        method: "PATCH",
        body: JSON.stringify(payload)
      }),
    copySavedView: (viewId: number, name?: string) =>
      request<SavedView>(`/saved-views/${viewId}/copy`, {
        method: "POST",
        body: JSON.stringify({ name })
      }),
    moveSavedView: (viewId: number, move: SavedViewMove) =>
      call("PATCH /saved-views/{view_id}/position", { path: { view_id: viewId }, body: move }),
    deleteSavedView: (view: Pick<SavedView, "id" | "name" | "query_revision">) =>
      call("DELETE /saved-views/{view_id}", {
        path: { view_id: view.id },
        body: { expected_name: view.name, expected_query_revision: view.query_revision }
      }),
    getPlaylist: (id: number, params?: { include_disabled_roots?: boolean }) => {
      const query = new URLSearchParams();
      if (params?.include_disabled_roots !== undefined) {
        query.set("include_disabled_roots", String(params.include_disabled_roots));
      }
      const suffix = query.toString();
      return request<PlaylistDetail>(`/playlists/${id}${suffix ? `?${suffix}` : ""}`);
    },
    listPlaylistItems: (id: number, params?: PlaylistListQuery) => {
      const suffix = audioListQueryString(params);
      return request<PaginatedAudioItems>(
        `/playlists/${id}/items${suffix ? `?${suffix}` : ""}`
      );
    },
    createPlaylist: (name: string, description?: string) => request<Playlist>("/playlists", {
      method: "POST",
      body: JSON.stringify({ name, description })
    }),
    createSmartPlaylist: (savedViewId: number, name?: string, description?: string) =>
      request<Playlist>("/playlists/smart", {
        method: "POST",
        body: JSON.stringify({ saved_view_id: savedViewId, name, description })
      }),
    updatePlaylist: (playlistId: number, name: string) =>
      request<Playlist>(`/playlists/${playlistId}`, {
        method: "PATCH",
        body: JSON.stringify({ name })
      }),
    previewPlaylistDeletion: (id: number) =>
      call("GET /playlists/{playlist_id}/deletion-preview", { path: { playlist_id: id } }),
    deletePlaylist: (playlist_id: number, expected_revision: string) =>
      call("DELETE /playlists/{playlist_id}", { path: { playlist_id }, body: { expected_revision } }),
    addToPlaylist: (playlistId: number, audioId: number, mediaVersion: string) =>
      call("POST /playlists/{playlist_id}/items", {
        path: { playlist_id: playlistId },
        body: { audio_id: audioId, media_version: mediaVersion }
      }),
    removePlaylistItem: (playlistId: number, playlistItemId: number) =>
      request<{ ok: boolean }>(`/playlists/${playlistId}/items/${playlistItemId}`, {
        method: "DELETE"
      }),
    movePlaylistItem: (playlistId: number, itemId: number, move: PlaylistItemMove) =>
      request<{ ok: boolean }>(`/playlists/${playlistId}/items/${itemId}/position`, {
        method: "PATCH",
        body: JSON.stringify(move)
      }),
    playlistExportUrl: (playlistId: number, format: "json" | "m3u") =>
      appendAccessToken(
        `${getApiBase()}/playlists/${playlistId}/export?format=${encodeURIComponent(format)}`
      )
  };
}
