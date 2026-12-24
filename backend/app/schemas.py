import json
from typing import Annotated, Any, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator


AudioSortMode = Literal[
    "default",
    "title_asc",
    "title_desc",
    "author_asc",
    "created_desc",
    "updated_desc",
    "duration_asc",
    "duration_desc",
    "play_count_desc",
]

TagName = Annotated[str, Field(max_length=80)]
MAX_TRANSCRIPT_CHARACTERS = 5_000_000
MAX_TRANSCRIPT_SEGMENT_CHARACTERS = 20_000
MAX_STRUCTURED_METADATA_BYTES = 64 * 1024


class LibraryRootCreate(BaseModel):
    path: str = Field(min_length=1, max_length=4096)


class LibraryRootUpdate(BaseModel):
    is_enabled: Optional[bool] = None


class AudioUpdate(BaseModel):
    title_user: Optional[str] = Field(default=None, max_length=500)
    author_user: Optional[str] = Field(default=None, max_length=500)
    album_user: Optional[str] = Field(default=None, max_length=500)
    description_user: Optional[str] = Field(default=None, max_length=20_000)
    language: Optional[str] = Field(default=None, max_length=64)
    is_favorite: Optional[bool] = None


class MediaVersion(BaseModel):
    media_version: str = Field(min_length=1, max_length=128)


class UploadPreviewRequest(BaseModel, extra="forbid"):
    audio_id: int | None = Field(default=None, gt=0)
    media_version: str | None = Field(default=None, min_length=1, max_length=128)
    task_id: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def one_target(self):
        if self.task_id is not None:
            if self.audio_id is not None or self.media_version is not None:
                raise ValueError("A retry targets only the original task")
        elif self.audio_id is None or self.media_version is None:
            raise ValueError("Select a recording and its media version")
        return self


class AudioExpected(AudioUpdate):
    # Previously published model output can exceed the limit for new writes.
    language: Optional[str] = Field(default=None, max_length=MAX_STRUCTURED_METADATA_BYTES)


class AudioPatch(MediaVersion):
    changes: AudioUpdate
    expected: AudioExpected

    @model_validator(mode="after")
    def matching_fields(self):
        keys = self.changes.model_fields_set
        if not keys or keys != self.expected.model_fields_set:
            raise ValueError("Each changed field needs its original value")
        if "is_favorite" in keys and self.changes.is_favorite is None:
            raise ValueError("Favorite must be boolean")
        return self


class PlaybackPositionUpdate(MediaVersion):
    last_position_seconds: float = Field(ge=0, allow_inf_nan=False)


class PlaybackEventCreate(MediaVersion):
    start_position_seconds: float = Field(default=0, ge=0, allow_inf_nan=False)


class PlaybackEventUpdate(BaseModel):
    listened_seconds: float = Field(ge=0, allow_inf_nan=False)
    end_position_seconds: float = Field(ge=0, allow_inf_nan=False)
    completed: bool = False
    finish: bool = False
    end_reason: Optional[Literal["paused", "ended", "track_change", "closed"]] = None


class PlaybackQueueResolveRequest(BaseModel):
    audio_ids: List[int] = Field(min_length=1, max_length=500)


class RelocateAudioRequest(MediaVersion):
    expected_file_path: str = Field(min_length=1, max_length=4096)
    file_path: str = Field(min_length=1, max_length=4096)


class DuplicateHashConfirmRequest(BaseModel):
    audio_ids: list[Annotated[int, Field(gt=0, le=2**53 - 1)]] = Field(min_length=2)


class SafeRelinkPreviewRequest(BaseModel):
    candidate_path: str = Field(min_length=1, max_length=4096)


class SafeRelinkCommitRequest(SafeRelinkPreviewRequest):
    expected_audio_updated_at: str = Field(min_length=1)
    expected_candidate_revision: str = Field(min_length=64, max_length=64)
    expected_file_size: int = Field(ge=0)
    expected_mtime_ns: str = Field(pattern=r"^-?[0-9]{1,20}$")


class TagsAddRequest(MediaVersion):
    tags: List[TagName] = Field(min_length=1, max_length=50)
    source: Literal["user"] = "user"


class SuggestionAcceptance(MediaVersion):
    task_id: int = Field(gt=0)
    attempt: int = Field(ge=0)
    kind: Literal["description", "tags"]
    expected_description: str | None = Field(default=None, max_length=20_000)
    tags: list[TagName] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def require_target(self):
        if self.kind == "description":
            if self.tags or self.expected_description is None:
                raise ValueError("A description needs its previous value")
        elif not self.tags or self.expected_description is not None:
            raise ValueError("Select at least one suggested tag")
        return self


class TagUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=80)


class DeleteRequest(BaseModel):
    expected_revision: str = Field(min_length=64, max_length=64)


class AudioDeleteRequest(DeleteRequest, MediaVersion):
    pass


class SavedViewDelete(BaseModel):
    expected_name: str = Field(min_length=1, max_length=80)
    expected_query_revision: str = Field(min_length=64, max_length=64)


class TagMergeRequest(BaseModel):
    expected_source_name: str = Field(min_length=1)
    expected_target_name: str = Field(min_length=1)
    target_tag_id: int


class PlaylistCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: Optional[str] = Field(default=None, max_length=500)


class PlaylistUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class PlaylistItemAdd(MediaVersion):
    audio_id: int


class PlaylistItemMove(BaseModel):
    before_item_id: int | None = Field(default=None, gt=0)
    after_item_id: int | None = Field(default=None, gt=0)
    direction: Literal["up", "down"] | None = None

    @model_validator(mode="after")
    def one_destination(self):
        if sum(v is not None for v in (self.before_item_id, self.after_item_id, self.direction)) != 1:
            raise ValueError("Specify one playlist destination")
        return self


class PlaylistItemsReorder(BaseModel):
    item_ids: List[int] = Field(min_length=1, max_length=500)


class TranscriptSegmentCreate(BaseModel):
    segment_index: int = Field(ge=0)
    start_seconds: float = Field(allow_inf_nan=False)
    end_seconds: float = Field(allow_inf_nan=False)
    text: str = Field(max_length=MAX_TRANSCRIPT_SEGMENT_CHARACTERS)


class TranscriptTarget(MediaVersion):
    # Null is an assertion that no current revision exists.
    expected_revision_id: int | None = Field(gt=0)


class TranscriptDeleteRequest(DeleteRequest, TranscriptTarget):
    pass


class TranscriptCreate(TranscriptTarget):
    language: Optional[str] = Field(default=None, max_length=64)
    full_text: str = Field(max_length=MAX_TRANSCRIPT_CHARACTERS)
    model_name: Optional[str] = Field(default=None, max_length=256)
    provider_name: Optional[str] = Field(default=None, max_length=128)
    source_type: Literal["asr", "manual", "agent"] = "asr"
    task_config_summary: Optional[dict] = None
    glossary_version: Optional[str] = Field(default=None, max_length=128)
    quality_metrics: Optional[dict] = None
    segments: List[TranscriptSegmentCreate] = Field(
        default_factory=list,
        max_length=10_000,
    )

    @model_validator(mode="after")
    def validate_segment_indexes(self):
        indexes = [segment.segment_index for segment in self.segments]
        if indexes != list(range(len(indexes))):
            raise ValueError(
                "segment indexes must be unique, ordered, and start at zero"
            )
        if (
            sum(len(segment.text) for segment in self.segments)
            > MAX_TRANSCRIPT_CHARACTERS
        ):
            raise ValueError("combined segment text is too large")
        for name, value in (
            ("task_config_summary", self.task_config_summary),
            ("quality_metrics", self.quality_metrics),
        ):
            if value is not None and len(
                json.dumps(value, ensure_ascii=False).encode("utf-8")
            ) > MAX_STRUCTURED_METADATA_BYTES:
                raise ValueError(f"{name} is too large")
        return self


class TranscriptUpdate(BaseModel):
    full_text: str = Field(max_length=MAX_TRANSCRIPT_CHARACTERS)
    expected_updated_at: str = Field(min_length=1)


class TranscriptSegmentUpdate(BaseModel):
    id: int = Field(gt=0)
    text: str = Field(max_length=MAX_TRANSCRIPT_SEGMENT_CHARACTERS)


class TranscriptSegmentsUpdate(BaseModel):
    expected_updated_at: str = Field(min_length=1)
    segments: List[TranscriptSegmentUpdate] = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def validate_combined_segment_text(self):
        if (
            sum(len(segment.text) for segment in self.segments)
            > MAX_TRANSCRIPT_CHARACTERS
        ):
            raise ValueError("combined segment text is too large")
        return self


class TranscriptChapterCreate(BaseModel):
    expected_revision_id: int = Field(gt=0)
    title: str = Field(min_length=1, max_length=200)
    start_seconds: float = Field(ge=0, allow_inf_nan=False)
    end_seconds: float = Field(gt=0, allow_inf_nan=False)


class TranscriptEntryVersion(BaseModel):
    expected_revision_id: int = Field(gt=0)
    expected_updated_at: str = Field(min_length=1, max_length=64)


class TranscriptChapterUpdate(TranscriptEntryVersion):
    title: Optional[str] = Field(default=None, min_length=1, max_length=200)
    start_seconds: Optional[float] = Field(
        default=None,
        ge=0,
        allow_inf_nan=False,
    )
    end_seconds: Optional[float] = Field(
        default=None,
        gt=0,
        allow_inf_nan=False,
    )


class TranscriptChapterMerge(BaseModel):
    expected_revision_id: int = Field(gt=0)
    chapter_versions: dict[int, str] = Field(min_length=2, max_length=100)
    title: Optional[str] = Field(default=None, min_length=1, max_length=200)


class TranscriptIssueUpdate(TranscriptEntryVersion):
    status: Literal["open", "resolved", "dismissed"]
    closed_reason: Optional[str] = Field(default=None, max_length=500)


class SettingUpdate(BaseModel):
    key: str = Field(min_length=1, max_length=120)
    value: str = Field(max_length=16_384)


class SettingsSectionUpdate(BaseModel):
    expected_revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    credential: Literal["keep", "replace", "clear"] = "keep"
    approved_endpoint: str | None = None
    values: dict[str, str] = Field(min_length=1, max_length=32)

    @field_validator("values")
    @classmethod
    def validate_setting_values(cls, values: dict[str, str]):
        if any(not key or len(key) > 120 for key in values):
            raise ValueError("setting keys must contain between 1 and 120 characters")
        if any(len(value) > 16_384 for value in values.values()):
            raise ValueError("setting values must not exceed 16384 characters")
        return values


class DatabaseBackupCreate(BaseModel):
    name: Optional[str] = Field(default=None, max_length=80)


class ApplicationUpdatePrepare(BaseModel):
    target_version: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$",
    )


SavedViewBaseMode = Literal[
    "library",
    "favorites",
    "missingDescription",
    "transcribed",
    "missing",
    "aiFailed",
]


class SavedViewQuery(BaseModel):
    schema_version: Literal[1] = 1
    view: SavedViewBaseMode = "library"
    q: str = Field(default="", max_length=500)
    tag_id: Optional[int] = Field(default=None, gt=0)
    tag_ids: List[int] = Field(default_factory=list, max_length=50)
    excluded_tag_ids: List[int] = Field(default_factory=list, max_length=50)
    tag_mode: Literal["and", "or"] = "and"
    library_root_id: Optional[int] = Field(default=None, gt=0)
    transcript_filter: Literal["all", "yes", "no"] = "all"
    missing_filter: Literal["all", "available", "missing", "aiFailed"] = "all"
    sort: AudioSortMode = "default"
    display_mode: Literal["list"] = "list"


class SavedViewCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    query: SavedViewQuery


class SavedViewUpdate(BaseModel):
    expected_name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    expected_query_revision: Optional[str] = Field(default=None, min_length=64, max_length=64)
    name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    query: Optional[SavedViewQuery] = None

    @model_validator(mode="after")
    def require_change(self):
        if self.name is None and self.query is None:
            raise ValueError("name or query is required")
        if (self.name is None) != (self.expected_name is None):
            raise ValueError("name and expected_name must be provided together")
        if (self.query is None) != (self.expected_query_revision is None):
            raise ValueError("query and expected_query_revision must be provided together")
        return self


class SavedViewCopy(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=80)


class SavedViewMove(BaseModel):
    direction: Literal["up", "down"]
    expected_neighbor_id: int = Field(gt=0)


class SmartPlaylistCreate(BaseModel):
    saved_view_id: int = Field(gt=0)
    name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    description: Optional[str] = Field(default=None, max_length=500)


class LLMConfig(BaseModel):
    endpoint: str = Field(min_length=1, max_length=2048)
    model_name: str = Field(min_length=1, max_length=256)
    api_key: Optional[str] = Field(default=None, max_length=8192)
    timeout: int = Field(default=60, ge=1, le=3600)
    max_tokens: Optional[int] = Field(default=800, gt=0)
    temperature: Optional[float] = Field(
        default=0.2,
        ge=0,
        le=2,
        allow_inf_nan=False,
    )


class LLMModelDiscoveryConfig(BaseModel):
    endpoint: str = Field(min_length=1, max_length=2048)
    api_key: Optional[str] = Field(default=None, max_length=8192)
    timeout: int = Field(default=60, ge=1, le=3600)


class BatchFilter(BaseModel, extra="forbid"):
    q: str | None = None
    tag: str | None = None
    tag_ids: list[int] | None = None
    excluded_tag_ids: list[int] | None = None
    tag_mode: Literal["and", "or"] = "and"
    library_root_id: int | None = None
    has_transcript: bool | None = None
    transcript_status: str | None = None
    ai_status: str | None = None
    favorite: bool | None = None
    missing: bool | None = None
    missing_description: bool | None = None
    include_disabled_roots: bool = False
    sort: AudioSortMode = "default"


class BatchPreviewRequest(BaseModel, extra="forbid"):
    result_revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    retry_batch_id: str | None = Field(default=None, min_length=1, max_length=64)
    saved_view_id: int | None = Field(default=None, gt=0)
    kind: Literal["analyze", "transcribe"]
    playlist_id: int | None = Field(default=None, gt=0)
    filters: BatchFilter = Field(default_factory=BatchFilter)
    audio_ids: list[Annotated[int, Field(gt=0)]] | None = Field(default=None, min_length=1, max_length=50000)


class BatchAudioRequest(BaseModel):
    audio_ids: List[Annotated[int, Field(gt=0)]] = Field(
        min_length=1,
        max_length=500,
    )


AgentScopeKind = Literal[
    "library",
    "audio",
    "selection",
    "playlist",
    "saved_view",
    "tag",
    "library_root",
]


class AgentScope(BaseModel):
    kind: AgentScopeKind = "library"
    audio_id: Optional[int] = Field(default=None, gt=0)
    audio_ids: List[int] = Field(default_factory=list, max_length=500)
    playlist_id: Optional[int] = Field(default=None, gt=0)
    saved_view_id: Optional[int] = Field(default=None, gt=0)
    tag_id: Optional[int] = Field(default=None, gt=0)
    library_root_id: Optional[int] = Field(default=None, gt=0)

    @model_validator(mode="after")
    def validate_scope_reference(self):
        expected = {
            "audio": self.audio_id,
            "selection": self.audio_ids,
            "playlist": self.playlist_id,
            "saved_view": self.saved_view_id,
            "tag": self.tag_id,
            "library_root": self.library_root_id,
        }
        if self.kind != "library" and not expected[self.kind]:
            raise ValueError(f"{self.kind} scope reference is required")
        return self


class SegmentSearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    scope: AgentScope = Field(default_factory=AgentScope)
    limit: int = Field(default=20, ge=1, le=100)
    mode: Literal["auto", "fts", "hybrid"] = "auto"


class AgentConversationCreate(BaseModel):
    expected_scope_revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    title: Optional[str] = Field(default=None, max_length=80)
    scope: AgentScope = Field(default_factory=AgentScope)


class AgentConversationUpdate(BaseModel):
    next_scope_revision: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    expected_scope_revision: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    title: Optional[str] = Field(default=None, min_length=1, max_length=80)
    scope: Optional[AgentScope] = None

    @model_validator(mode="after")
    def require_conversation_change(self):
        if self.scope is not None and not (self.expected_scope_revision and self.next_scope_revision):
            raise ValueError("Changing scope requires its revision")
        if self.title is None and self.scope is None:
            raise ValueError("title or scope is required")
        return self


class AgentRunCreate(BaseModel):
    confirm_scope_change: bool = Field(default=False, strict=True)
    expected_scope_revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    content: str = Field(min_length=1, max_length=4000)


class AgentOperationApproval(BaseModel):
    fingerprint: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")


class RestoreConfirmation(BaseModel):
    expected_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ArchiveImportExecute(BaseModel):
    archive_id: str = Field(min_length=1, max_length=120, pattern=r"^[A-Za-z0-9._-]+$")
    fingerprint: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")


class OrganizationRunOptions(BaseModel):
    transcribe_missing: bool = False
    generate_corrections: bool = True
    generate_tags: bool = True
    generate_description: bool = True
    generate_chapters: bool = True


class OrganizationRunCreate(BaseModel):
    preview_fingerprint: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    scope: AgentScope = Field(default_factory=AgentScope)
    options: OrganizationRunOptions = Field(default_factory=OrganizationRunOptions)


class ConfirmedOrganizationRun(OrganizationRunCreate):
    preview_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


class OrganizationProposalDecision(BaseModel):
    expected_review_revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    decision: Literal["accepted", "rejected", "skipped", "pending"]
    edited_value: Optional[Any] = None
    note: Optional[str] = Field(default=None, max_length=500)

    @field_validator("edited_value")
    @classmethod
    def validate_edited_value_size(cls, value: Any):
        if value is not None and len(
            json.dumps(value, ensure_ascii=False).encode("utf-8")
        ) > MAX_STRUCTURED_METADATA_BYTES:
            raise ValueError("edited_value is too large")
        return value


ProposalKind = Literal["correction", "tag", "description", "chapter"]


def _all_proposal_kinds() -> list[ProposalKind]:
    return ["correction", "tag", "description", "chapter"]


class OrganizationRunApply(BaseModel):
    expected_review_revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    categories: list[ProposalKind] = Field(
        default_factory=_all_proposal_kinds,
        min_length=1,
    )



BatchOrganizationAction = Literal[
    "add_tags",
    "remove_tags",
    "add_to_playlist",
    "set_favorite",
]


class BatchOrganizationRequest(BaseModel):
    media_versions: dict[int, str] = Field(min_length=1, max_length=500)
    audio_ids: List[int] = Field(min_length=1, max_length=500)
    action: BatchOrganizationAction
    tag_names: List[TagName] = Field(default_factory=list, max_length=50)
    tag_ids: List[int] = Field(default_factory=list, max_length=50)
    playlist_id: Optional[int] = None
    is_favorite: Optional[bool] = None

    @model_validator(mode="after")
    def validate_action_payload(self):
        if self.action == "add_tags" and not any(name.strip() for name in self.tag_names):
            raise ValueError("tag_names is required for add_tags")

        if self.action == "remove_tags" and not self.tag_ids:
            raise ValueError("tag_ids is required for remove_tags")

        if self.action == "add_to_playlist" and self.playlist_id is None:
            raise ValueError("playlist_id is required for add_to_playlist")

        if self.action == "set_favorite" and self.is_favorite is None:
            raise ValueError("is_favorite is required for set_favorite")

        return self
