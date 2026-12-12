import type * as Wire from "./api/generated";

export type LibraryRoot = Wire.LibraryRootResponse;

// Query strings omit unset filters. Saved views materialize the server defaults.
type QueryParams<T> = { [K in keyof T]: NonNullable<T[K]> };
export type AudioListQuery = QueryParams<Wire.AudioListQuery>;
export type PlaylistListQuery = QueryParams<Wire.PlaylistListQuery>;
export type AudioSortMode = NonNullable<AudioListQuery["sort"]>;

export type SavedViewQuery = Wire.SavedViewQuery & Required<Omit<
  Wire.SavedViewQuery, "tag_ids" | "excluded_tag_ids" | "tag_mode"
>>;
export type SavedViewMode = SavedViewQuery["view"];
export type SavedView = Omit<Wire.SavedViewResponse, "query"> & {
  query: SavedViewQuery | null;
};

export type Tag = Wire.TagResponse;

export type TagMergeResult = Wire.TagMergeResponse;

export type SearchHit = Wire.SearchHitResponse;

export type AgentScope =
  | { kind: "library" }
  | { kind: "audio"; audio_id: number }
  | { kind: "selection"; audio_ids: number[] }
  | { kind: "playlist"; playlist_id: number }
  | { kind: "saved_view"; saved_view_id: number }
  | { kind: "tag"; tag_id: number }
  | { kind: "library_root"; library_root_id: number };

export type AgentCitation = Wire.AgentCitationResponse;

export type AgentMessage = Wire.AgentMessageResponse & { role: "user" | "assistant" };
export type AgentOperationItem = Wire.AgentOperationItemResponse;
export type AgentOperationPlan = Wire.AgentOperationPlanResponse & { failure_policy: "atomic" };
export type AgentRun = Omit<Wire.AgentRunResponse, "scope" | "message" | "operation_plan"> & {
  scope: AgentScope;
  status: "pending" | "running" | "cancel_requested" | "done" | "failed" | "canceled";
  message?: AgentMessage | null;
  operation_plan?: AgentOperationPlan | null;
};
export type AgentConversation = Omit<Wire.AgentConversationResponse, "scope" | "messages" | "runs"> & {
  scope: AgentScope;
  messages?: AgentMessage[] | null;
  runs?: AgentRun[] | null;
};

export type OrganizationRunOptions = Wire.OrganizationRunOptionsResponse;
export type OrganizationRunStep = Wire.OrganizationRunStepResponse & {
  stage: "preflight" | "transcribe" | "validate" | "review" | "enrich" | "apply" | "reindex" | "verify";
};

export type OrganizationProposalKind = "correction" | "tag" | "description" | "chapter";

export type OrganizationProposal = Omit<Wire.OrganizationProposalResponse, "evidence" | "diff"> & {
  kind: OrganizationProposalKind;
  evidence: Array<{
    segment_id?: number;
    start_seconds?: number;
    end_seconds?: number;
    quote?: string;
  }>;
  diff: Array<{ op: string; before: string; after: string }>;
};

export type OrganizationRun = Omit<Wire.OrganizationRunResponse, "scope" | "steps" | "proposals"> & {
  scope: AgentScope;
  steps?: OrganizationRunStep[] | null;
  proposals?: OrganizationProposal[] | null;
};

export type AudioItem = Wire.AudioItemResponse;

export type PaginatedAudioItems = Wire.PaginatedAudioItemsResponse;

export type LibraryImportResult = Wire.LibraryImportResponse;

export type ActivityItem = Wire.ActivityItemResponse;

export type ActivityFeed = Wire.ActivityFeedResponse;

export type AudioDetail = Wire.AudioDetailResponse;

export type PlaybackQueueResolution = Wire.PlaybackQueueResponse;

export type PlaybackEvent = Wire.PlaybackEventResponse;

export type StatisticsOverview = {
  generated_at: string;
  period_days: number;
  period_started_at: string;
  library: {
    total_items: number;
    playable_items: number;
    missing_items: number;
    disabled_items: number;
    detached_items: number;
    favorite_items: number;
    ai_failed_items: number;
    total_duration_seconds: number;
    total_size_bytes: number;
    total_play_count: number;
  };
  coverage: Record<
    "transcript" | "description" | "tags" | "cover" | "metadata",
    { count: number; total: number }
  >;
  formats: Array<{
    format: string;
    count: number;
    duration_seconds: number;
    size_bytes: number;
  }>;
  duration_buckets: Array<{
    key: "under_5m" | "5_to_20m" | "20_to_60m" | "over_60m" | "unknown";
    count: number;
  }>;
  roots: Array<{
    id: number;
    path: string;
    is_enabled: boolean;
    item_count: number;
    missing_count: number;
    duration_seconds: number;
    size_bytes: number;
  }>;
  top_tags: Array<{ id: number; name: string; item_count: number }>;
  ingest_timeline: Array<{ period: string; count: number }>;
  listening: {
    event_count: number;
    listened_seconds: number;
    completed_count: number;
    unique_audio_count: number;
    active_days: number;
    top_audio: Array<{
      audio_id: number;
      title: string;
      author: string;
      event_count: number;
      listened_seconds: number;
    }>;
    recent_events: Array<{
      event_id: number;
      audio_id: number;
      title: string;
      author: string;
      started_at: string;
      listened_seconds: number;
      completed: boolean;
    }>;
    daily: Array<{
      date: string;
      event_count: number;
      listened_seconds: number;
      completed_count: number;
    }>;
  };
};

export type Playlist = Omit<Wire.PlaylistResponse, "kind" | "query" | "invalid_references"> & {
  kind?: "manual" | "smart";
  query?: SavedViewQuery | null;
  invalid_references?: string[];
};
export type PlaylistDetail = Omit<Wire.PlaylistDetailResponse, "playlist"> & { playlist: Playlist };

export type TranscriptSegment = Wire.TranscriptSegmentResponse;

export type TranscriptChapter = Wire.TranscriptChapterResponse;

export type TranscriptIssue = Wire.TranscriptIssueResponse;

export type TranscriptRevisionSummary = Wire.TranscriptRevisionResponse;

export type TranscriptSegmentEdit = Pick<TranscriptSegment, "id" | "text">;

export type Transcript = Wire.TranscriptResponse;

export type AITask = Wire.AITaskResponse;

export type ScanTask = Wire.ScanTaskResponse;

export type LibraryHealthTask = Wire.LibraryHealthTaskResponse;

export type LibraryDuplicateAudio = Wire.LibraryDuplicateAudioResponse;

export type LibraryDuplicateGroup = Wire.LibraryDuplicateGroupResponse;

export type LibraryHealthRoot = Wire.LibraryHealthRootResponse;

export type MissingAudioHealthItem = Wire.MissingAudioHealthItemResponse;

export type LibraryHealthSummary = Wire.LibraryHealthSummaryResponse;

export type SafeRelinkCandidate = Wire.SafeRelinkCandidateResponse;

export type SafeRelinkCandidates = Wire.SafeRelinkCandidatesResponse;

export type SafeRelinkPreview = Wire.SafeRelinkPreviewResponse;

export type WhisperComponentStatus = Wire.WhisperComponentResponse;

export type ExternalAsrPreprocessingStatus = Wire.ExternalPreprocessingResponse;

export type DatabaseBackup = Wire.DatabaseBackupResponse;

export type ApplicationUpdatePreparation = Wire.ApplicationUpdatePreparationResponse;

export type DatabaseRestoreBlocker = Wire.DatabaseRestoreBlockerResponse;

export type DatabaseRestorePreflight = Wire.DatabaseRestorePreflightResponse;

export type PendingDatabaseRestore = Wire.PendingDatabaseRestoreResponse;

export type DatabaseRestoreResult = Wire.DatabaseRestoreResultResponse;

export type DatabaseRestoreStatus = Wire.DatabaseRestoreStatusResponse;

export type PortableArchiveRecord = Wire.PortableArchiveResponse;

export type ArchiveImportDryRun = Wire.ArchiveImportDryRunResponse;

export type DiagnosticBundleRecord = Wire.DiagnosticBundleResponse;

export type AISuggestions = Wire.AISuggestionsResponse;

export type LLMConfigPayload = Wire.LLMConfig;

export type LLMModelDiscoveryPayload = Wire.LLMModelDiscoveryConfig;

export type LLMModelDiscoveryResult = Wire.LLMModelsResponse;

export type LLMTestResult = Wire.LLMTestResponse;

export type BatchTaskResult = Wire.BatchTaskResponse;

export type BatchOrganizationAction = Wire.BatchOrganizationRequest["action"];

export type BatchOrganizationPayload = Wire.BatchOrganizationRequest;

export type BatchOrganizationResult = Wire.BatchOrganizationResponse;

export function displayTitle(a: AudioItem): string {
  return a.title_user || a.title_original || a.file_name;
}

export function displayAuthor(a: AudioItem): string {
  return a.author_user || a.author_original || "";
}

export function displayDescription(a: AudioItem): string {
  return a.description_user || a.description_ai || a.description_original || "";
}

export function formatDuration(seconds?: number | null): string {
  if (!seconds && seconds !== 0) return "--:--";

  const s = Math.floor(seconds);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;

  if (h > 0) {
    return `${h}:${String(m).padStart(2, "0")}:${String(sec).padStart(2, "0")}`;
  }

  return `${m}:${String(sec).padStart(2, "0")}`;
}
