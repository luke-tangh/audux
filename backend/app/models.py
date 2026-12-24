from typing import Optional
from uuid import uuid4

from sqlalchemy.engine import Row
from sqlmodel import Field, SQLModel

from .time_utils import utc_now_iso


def new_identity() -> str:
    return uuid4().hex


def now_iso() -> str:
    return utc_now_iso()


class LibraryRoot(SQLModel, table=True):
    __tablename__ = "library_roots"

    __table_args__ = {"sqlite_autoincrement": True}
    id: Optional[int] = Field(default=None, primary_key=True)
    path: str = Field(unique=True, index=True)
    is_enabled: bool = True
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)


class AudioItem(SQLModel, table=True):
    __tablename__ = "audio_items"

    __table_args__ = {"sqlite_autoincrement": True}
    id: Optional[int] = Field(default=None, primary_key=True)

    public_id: str = Field(default_factory=new_identity, unique=True)
    media_version: str = Field(default_factory=new_identity)
    content_sha256: Optional[str] = Field(default=None, index=True)
    scan_stamp: Optional[str] = None
    # Descriptive only. Imported audio is not attached to any filesystem root.
    archive_root_id: Optional[int] = Field(default=None, foreign_key="library_roots.id", ondelete="SET NULL")
    archive_locator: Optional[str] = None
    analysis_task_id: Optional[int] = None
    analysis_attempt: Optional[int] = None
    file_path: str = Field(unique=True, index=True)
    file_name: str
    file_ext: Optional[str] = None
    file_size: Optional[int] = None
    file_mtime: Optional[str] = None
    file_hash: Optional[str] = None

    library_root_id: Optional[int] = Field(default=None, foreign_key="library_roots.id")

    title_original: Optional[str] = None
    title_user: Optional[str] = None

    author_original: Optional[str] = None
    author_user: Optional[str] = None

    album_original: Optional[str] = None
    album_user: Optional[str] = None

    description_original: Optional[str] = None
    description_user: Optional[str] = None
    description_ai: Optional[str] = None

    cover_path: Optional[str] = None
    cover_source: Optional[str] = None

    duration_seconds: Optional[float] = None
    bitrate: Optional[int] = None
    sample_rate: Optional[int] = None
    channels: Optional[int] = None

    language: Optional[str] = None

    transcript_status: str = "none"
    ai_status: str = "none"

    play_count: int = 0
    last_played_at: Optional[str] = None
    last_position_seconds: float = 0

    is_favorite: bool = False
    is_missing: bool = False
    missing_on_scan: bool = Field(default=False, exclude=True)

    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)


def audio_title(item: AudioItem | Row) -> str:
    """Use the same title for full recordings and projected SQLite rows."""
    return item.title_user or item.title_original or item.file_name


class PlaybackEvent(SQLModel, table=True):
    __tablename__ = "playback_events"

    __table_args__ = {"sqlite_autoincrement": True}
    id: Optional[int] = Field(default=None, primary_key=True)
    audio_id: int = Field(foreign_key="audio_items.id", index=True)
    media_version: str
    started_at: str = Field(default_factory=now_iso, index=True)
    ended_at: Optional[str] = None
    start_position_seconds: float = 0
    end_position_seconds: float = 0
    listened_seconds: float = 0
    completed: bool = False
    end_reason: Optional[str] = None


class Tag(SQLModel, table=True):
    __tablename__ = "tags"

    __table_args__ = {"sqlite_autoincrement": True}
    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(unique=True, index=True)
    source: str = "user"
    created_at: str = Field(default_factory=now_iso)


class AudioTag(SQLModel, table=True):
    __tablename__ = "audio_tags"

    audio_id: int = Field(foreign_key="audio_items.id", primary_key=True)
    tag_id: int = Field(foreign_key="tags.id", primary_key=True)
    created_at: str = Field(default_factory=now_iso)


class Playlist(SQLModel, table=True):
    __tablename__ = "playlists"

    __table_args__ = {"sqlite_autoincrement": True}
    id: Optional[int] = Field(default=None, primary_key=True)
    name: str
    description: Optional[str] = None
    kind: str = Field(default="manual", index=True)
    query_json: Optional[str] = None
    query_schema_version: Optional[int] = None
    last_refreshed_at: Optional[str] = None
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)


class PlaylistItem(SQLModel, table=True):
    __tablename__ = "playlist_items"

    __table_args__ = {"sqlite_autoincrement": True}
    id: Optional[int] = Field(default=None, primary_key=True)
    playlist_id: int = Field(foreign_key="playlists.id", index=True)
    audio_id: int = Field(foreign_key="audio_items.id", index=True)
    order_index: int
    created_at: str = Field(default_factory=now_iso)


class SavedView(SQLModel, table=True):
    __tablename__ = "saved_views"

    __table_args__ = {"sqlite_autoincrement": True}
    id: Optional[int] = Field(default=None, primary_key=True)
    name: str
    query_json: str
    schema_version: int = 1
    sort_order: int = 0
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)


class Transcript(SQLModel, table=True):
    __tablename__ = "transcripts"
    media_version: str

    __table_args__ = {"sqlite_autoincrement": True}
    id: Optional[int] = Field(default=None, primary_key=True)
    audio_id: int = Field(foreign_key="audio_items.id", index=True)
    revision_number: int = 1
    parent_revision_id: Optional[int] = Field(
        default=None,
        foreign_key="transcripts.id",
    )
    is_current: bool = Field(default=True, index=True)
    source_type: str = Field(default="asr", index=True)
    provider_name: Optional[str] = None
    language: Optional[str] = None
    full_text: str
    model_name: Optional[str] = None
    task_config_json: Optional[str] = None
    glossary_version: Optional[str] = None
    quality_metrics_json: Optional[str] = None
    status: str = "done"
    generated_at: str = Field(default_factory=now_iso)
    accepted_at: Optional[str] = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)


class TranscriptSegment(SQLModel, table=True):
    __tablename__ = "transcript_segments"

    __table_args__ = {"sqlite_autoincrement": True}
    id: Optional[int] = Field(default=None, primary_key=True)
    transcript_id: int = Field(foreign_key="transcripts.id", index=True)
    segment_index: int
    start_seconds: float
    end_seconds: float
    text: str


class TranscriptChapter(SQLModel, table=True):
    __tablename__ = "transcript_chapters"

    __table_args__ = {"sqlite_autoincrement": True}
    id: Optional[int] = Field(default=None, primary_key=True)
    transcript_id: int = Field(foreign_key="transcripts.id", index=True)
    chapter_index: int
    title: str
    start_seconds: float
    end_seconds: float
    source_type: str = "user"
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)


class TranscriptIssue(SQLModel, table=True):
    __tablename__ = "transcript_issues"

    __table_args__ = {"sqlite_autoincrement": True}
    id: Optional[int] = Field(default=None, primary_key=True)
    audio_id: int = Field(foreign_key="audio_items.id", index=True)
    transcript_id: int = Field(foreign_key="transcripts.id", index=True)
    segment_id: Optional[int] = Field(
        default=None,
        foreign_key="transcript_segments.id",
    )
    code: str = Field(index=True)
    severity: str = Field(index=True)
    evidence_json: str
    status: str = Field(default="open", index=True)
    closed_reason: Optional[str] = None
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)


class AITask(SQLModel, table=True):
    __tablename__ = "ai_tasks"

    __table_args__ = {"sqlite_autoincrement": True}
    id: Optional[int] = Field(default=None, primary_key=True)
    audio_id: int = Field(foreign_key="audio_items.id", index=True)
    task_type: str
    status: str = "pending"
    input_payload: Optional[str] = None
    output_payload: Optional[str] = None
    error_message: Optional[str] = None
    error_code: Optional[str] = None
    error_params: Optional[str] = None
    retry_count: int = 0
    created_at: str = Field(default_factory=now_iso)
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    updated_at: str = Field(default_factory=now_iso)


class TaskBatch(SQLModel, table=True):
    __tablename__ = "task_batches"
    id: str = Field(default_factory=new_identity, primary_key=True)
    kind: str
    provider_revision: str
    created_at: int = Field(index=True)


class BatchScope(SQLModel, table=True):
    """Only paged jobs have a list scope. Expire it with the confirmation."""

    __tablename__ = "batch_scopes"
    batch_id: str = Field(primary_key=True, foreign_key="task_batches.id", ondelete="CASCADE")
    query_digest: str


class BatchTarget(SQLModel, table=True):
    __tablename__ = "batch_targets"
    batch_id: str = Field(primary_key=True, foreign_key="task_batches.id", ondelete="CASCADE")
    audio_id: int = Field(primary_key=True)
    media_version: str
    source_digest: str
    state: str = "ready"
    task_id: Optional[int] = None
    reason: Optional[str] = None


class TaskAttempt(SQLModel, table=True):
    """Immutable history of previous attempts, archived when retrying."""

    __tablename__ = "task_attempts"
    task_id: int = Field(primary_key=True, foreign_key="ai_tasks.id", ondelete="CASCADE")
    attempt: int = Field(primary_key=True)
    status: str
    input_payload: Optional[str] = None
    output_payload: Optional[str] = None
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    started_at: Optional[str] = None
    finished_at: Optional[str] = None


class OrganizationTask(SQLModel, table=True):
    __tablename__ = "organization_tasks"
    run_id: int = Field(primary_key=True, foreign_key="organization_runs.id", ondelete="CASCADE")
    task_id: int = Field(primary_key=True, foreign_key="ai_tasks.id", ondelete="CASCADE")
    attempt: int = Field(primary_key=True)
    run_attempt: int = 1
    owned: bool


class Setting(SQLModel, table=True):
    __tablename__ = "settings"

    key: str = Field(primary_key=True)
    value: str
    updated_at: str = Field(default_factory=now_iso)


class ScanTask(SQLModel, table=True):
    __tablename__ = "scan_tasks"

    __table_args__ = {"sqlite_autoincrement": True}
    id: Optional[int] = Field(default=None, primary_key=True)
    root_id: int = Field(foreign_key="library_roots.id", index=True)

    status: str = "pending"

    total_files: int = 0
    processed_files: int = 0

    imported: int = 0
    updated: int = 0
    missing: int = 0

    error_message: Optional[str] = None
    error_code: Optional[str] = None
    error_params: Optional[str] = None

    created_at: str = Field(default_factory=now_iso)
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    updated_at: str = Field(default_factory=now_iso)


class LibraryHealthTask(SQLModel, table=True):
    __tablename__ = "library_health_tasks"

    __table_args__ = {"sqlite_autoincrement": True}
    id: Optional[int] = Field(default=None, primary_key=True)
    task_type: str = "health_check"
    status: str = "pending"
    input_json: Optional[str] = None
    result_json: Optional[str] = None
    total_items: int = 0
    processed_items: int = 0
    error_message: Optional[str] = None
    error_code: Optional[str] = None
    created_at: str = Field(default_factory=now_iso)
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    updated_at: str = Field(default_factory=now_iso)


class AgentConversation(SQLModel, table=True):
    __tablename__ = "agent_conversations"

    __table_args__ = {"sqlite_autoincrement": True}
    id: Optional[int] = Field(default=None, primary_key=True)
    title: str = "新会话"
    scope_json: str
    confirmed_scope_revision: str | None = None
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)


class AgentMessage(SQLModel, table=True):
    __tablename__ = "agent_messages"

    __table_args__ = {"sqlite_autoincrement": True}
    id: Optional[int] = Field(default=None, primary_key=True)
    conversation_id: int = Field(foreign_key="agent_conversations.id", index=True)
    role: str = Field(index=True)
    content: str
    run_id: Optional[int] = Field(default=None, index=True)
    created_at: str = Field(default_factory=now_iso)


class AgentRun(SQLModel, table=True):
    __tablename__ = "agent_runs"

    __table_args__ = {"sqlite_autoincrement": True}
    id: Optional[int] = Field(default=None, primary_key=True)
    conversation_id: int = Field(foreign_key="agent_conversations.id", index=True)
    user_message_id: int = Field(foreign_key="agent_messages.id")
    status: str = Field(default="pending", index=True)
    scope_json: str
    provider_revision: str = ""
    retrieval_mode: str = "fts"
    fallback_reason: Optional[str] = None
    max_steps: int = 6
    max_candidates: int = 20
    max_transcript_characters: int = 24000
    token_budget: int = 4800
    error_message: Optional[str] = None
    error_code: Optional[str] = None
    created_at: str = Field(default_factory=now_iso)
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    updated_at: str = Field(default_factory=now_iso)


class AgentScopeMember(SQLModel, table=True):
    __tablename__ = "agent_scope_members"
    run_id: int = Field(primary_key=True, foreign_key="agent_runs.id", ondelete="CASCADE")
    audio_id: int = Field(primary_key=True)
    public_id: str
    media_version: str


class AgentPlanSource(SQLModel, table=True):
    __tablename__ = "agent_plan_sources"
    plan_id: int = Field(primary_key=True, foreign_key="agent_operation_plans.id", ondelete="CASCADE")
    audio_id: int = Field(primary_key=True, index=True)
    revision_id: int = Field(primary_key=True)


class AgentRunStep(SQLModel, table=True):
    __tablename__ = "agent_run_steps"

    __table_args__ = {"sqlite_autoincrement": True}
    id: Optional[int] = Field(default=None, primary_key=True)
    run_id: int = Field(foreign_key="agent_runs.id", index=True)
    step_index: int
    kind: str
    status: str = "done"
    detail_json: Optional[str] = None
    created_at: str = Field(default_factory=now_iso)


class AgentToolCall(SQLModel, table=True):
    __tablename__ = "agent_tool_calls"

    __table_args__ = {"sqlite_autoincrement": True}
    id: Optional[int] = Field(default=None, primary_key=True)
    run_id: int = Field(foreign_key="agent_runs.id", index=True)
    step_id: Optional[int] = Field(default=None, foreign_key="agent_run_steps.id")
    tool_name: str
    arguments_json: str
    output_json: Optional[str] = None
    status: str = "done"
    error_message: Optional[str] = None
    created_at: str = Field(default_factory=now_iso)


class AgentCitation(SQLModel, table=True):
    __tablename__ = "agent_citations"

    __table_args__ = {"sqlite_autoincrement": True}
    id: Optional[int] = Field(default=None, primary_key=True)
    run_id: int = Field(foreign_key="agent_runs.id", index=True)
    message_id: int = Field(foreign_key="agent_messages.id", index=True)
    audio_id: int = Field(foreign_key="audio_items.id", index=True)
    transcript_id: Optional[int] = Field(default=None, foreign_key="transcripts.id")
    segment_id: Optional[int] = Field(default=None, foreign_key="transcript_segments.id")
    start_seconds: Optional[float] = None
    end_seconds: Optional[float] = None
    metadata_digest: str = ""
    metadata_fields: str = "[]"
    quote: str
    label: str
    created_at: str = Field(default_factory=now_iso)


class AgentOperationPlan(SQLModel, table=True):
    """Frozen low-risk write plan that requires a one-time approval in Audux."""

    __tablename__ = "agent_operation_plans"

    __table_args__ = {"sqlite_autoincrement": True}
    id: Optional[int] = Field(default=None, primary_key=True)
    run_id: int = Field(foreign_key="agent_runs.id", index=True)
    status: str = Field(default="awaiting_approval", index=True)
    failure_policy: str = "atomic"
    target_audio_ids_json: str
    source_metadata_json: str = "[]"
    fingerprint: str
    summary: str
    error_message: Optional[str] = None
    approved_at: Optional[str] = None
    executed_at: Optional[str] = None
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)


class AgentOperationItem(SQLModel, table=True):
    __tablename__ = "agent_operation_items"

    __table_args__ = {"sqlite_autoincrement": True}
    id: Optional[int] = Field(default=None, primary_key=True)
    plan_id: int = Field(foreign_key="agent_operation_plans.id", index=True)
    item_index: int
    tool_name: str = Field(index=True)
    audio_id: Optional[int] = Field(default=None, index=True)
    before_json: str
    after_json: str
    status: str = Field(default="pending", index=True)
    error_message: Optional[str] = None
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)


class AgentOperationAuditEvent(SQLModel, table=True):
    __tablename__ = "agent_operation_audit_events"

    __table_args__ = {"sqlite_autoincrement": True}
    id: Optional[int] = Field(default=None, primary_key=True)
    plan_id: int = Field(foreign_key="agent_operation_plans.id", index=True)
    event_type: str = Field(index=True)
    detail_json: str
    created_at: str = Field(default_factory=now_iso)


class McpAuditEvent(SQLModel, table=True):
    __tablename__ = "mcp_audit_events"

    __table_args__ = {"sqlite_autoincrement": True}
    id: Optional[int] = Field(default=None, primary_key=True)
    tool_name: str = Field(index=True)
    status: str = Field(index=True)
    arguments_json: str
    scope_audio_count: int
    error_code: Optional[str] = None
    created_at: str = Field(default_factory=now_iso)


class OrganizationRun(SQLModel, table=True):
    """A frozen, auditable v0.8 organization workflow."""

    __tablename__ = "organization_runs"

    __table_args__ = {"sqlite_autoincrement": True}
    id: Optional[int] = Field(default=None, primary_key=True)
    status: str = Field(default="pending", index=True)
    current_stage: str = Field(default="preflight", index=True)
    scope_json: str
    options_json: str
    target_count: int = 0
    processed_count: int = 0
    failed_count: int = 0
    pending_review_count: int = 0
    remote_characters: int = 0
    error_message: Optional[str] = None
    error_code: Optional[str] = None
    created_at: str = Field(default_factory=now_iso)
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    updated_at: str = Field(default_factory=now_iso)


class OrganizationRunTarget(SQLModel, table=True):
    __tablename__ = "organization_run_targets"
    media_version: str
    upload_digest: Optional[str] = None
    title_digest: Optional[str] = None

    __table_args__ = {"sqlite_autoincrement": True}
    id: Optional[int] = Field(default=None, primary_key=True)
    run_id: int = Field(foreign_key="organization_runs.id", index=True)
    audio_id: int = Field(foreign_key="audio_items.id", index=True)
    source_transcript_id: Optional[int] = Field(
        default=None,
        foreign_key="transcripts.id",
    )
    status: str = Field(default="pending", index=True)
    error_message: Optional[str] = None
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)


class OrganizationRunStep(SQLModel, table=True):
    __tablename__ = "organization_run_steps"

    __table_args__ = {"sqlite_autoincrement": True}
    id: Optional[int] = Field(default=None, primary_key=True)
    run_id: int = Field(foreign_key="organization_runs.id", index=True)
    stage: str
    step_index: int
    status: str = Field(default="pending", index=True)
    processed_count: int = 0
    failed_count: int = 0
    detail_json: Optional[str] = None
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    updated_at: str = Field(default_factory=now_iso)


class OrganizationProposal(SQLModel, table=True):
    __tablename__ = "organization_proposals"

    __table_args__ = {"sqlite_autoincrement": True}
    id: Optional[int] = Field(default=None, primary_key=True)
    run_id: int = Field(foreign_key="organization_runs.id", index=True)
    audio_id: int = Field(foreign_key="audio_items.id", index=True)
    source_transcript_id: Optional[int] = Field(
        default=None,
        foreign_key="transcripts.id",
    )
    source_segment_id: Optional[int] = Field(
        default=None,
        foreign_key="transcript_segments.id",
    )
    kind: str = Field(index=True)
    status: str = Field(default="pending", index=True)
    dedupe_key: str
    original_value_json: str
    proposed_value_json: str
    evidence_json: str
    rationale: Optional[str] = None
    confidence: str = "unknown"
    decision_note: Optional[str] = None
    decided_at: Optional[str] = None
    applied_at: Optional[str] = None
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)


class OrganizationAuditEvent(SQLModel, table=True):
    __tablename__ = "organization_audit_events"

    __table_args__ = {"sqlite_autoincrement": True}
    id: Optional[int] = Field(default=None, primary_key=True)
    run_id: int = Field(foreign_key="organization_runs.id", index=True)
    proposal_id: Optional[int] = Field(
        default=None,
        foreign_key="organization_proposals.id",
    )
    audio_id: Optional[int] = Field(default=None, foreign_key="audio_items.id")
    event_type: str = Field(index=True)
    detail_json: str
    created_at: str = Field(default_factory=now_iso)
