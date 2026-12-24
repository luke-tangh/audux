"""Portable archive v5 field allowlists, independent of database schema additions.

The root path is represented by a label. Audio paths become relative locators.
Runtime settings, task inputs and managed cover paths never enter this format.
"""

import json
from typing import Final
from urllib.parse import unquote


def encode_locator(path: str) -> str:
    """Escape reserved characters inside POSIX names, preserving the component separators."""
    return path.replace("%", "%25").replace(":", "%3A").replace(chr(92), "%5C")


def validate_locator(value: object) -> str:
    # The wire value stays encoded in the database. It is never joined to a local root.
    if (not isinstance(value, str) or any(part in ("", ".", "..") for part in value.split("/"))
            or "\x00" in value or encode_locator(unquote(value)) != value):
        raise ValueError("Invalid archive relative locator")
    return value


def is_archive_root(path: str) -> bool:
    return path.startswith("audux-archive://")


PORTABLE_FIELDS: Final[dict[str, frozenset[str]]] = {
    "library_roots": frozenset("id label is_enabled created_at updated_at".split()),
    "audio_items": frozenset(
        "id public_id media_version content_sha256 file_name file_ext file_size file_mtime file_hash library_root_id title_original title_user author_original author_user album_original album_user description_original description_user description_ai cover_source duration_seconds bitrate sample_rate channels language transcript_status ai_status play_count last_played_at last_position_seconds is_favorite is_missing created_at updated_at relative_locator cover_path".split()
    ),
    "playback_events": frozenset(
        "id audio_id media_version started_at ended_at start_position_seconds end_position_seconds listened_seconds completed end_reason".split()
    ),
    "tags": frozenset("id name source created_at".split()),
    "audio_tags": frozenset("audio_id tag_id created_at".split()),
    "playlists": frozenset(
        "id name description kind query_json query_schema_version last_refreshed_at created_at updated_at".split()
    ),
    "playlist_items": frozenset(
        "id playlist_id audio_id order_index created_at".split()
    ),
    "saved_views": frozenset(
        "id name query_json schema_version sort_order created_at updated_at".split()
    ),
    "transcripts": frozenset(
        "media_version id audio_id revision_number parent_revision_id is_current source_type provider_name language full_text model_name glossary_version quality_metrics_json status generated_at accepted_at updated_at".split()
    ),
    "transcript_segments": frozenset(
        "id transcript_id segment_index start_seconds end_seconds text".split()
    ),
    "transcript_chapters": frozenset(
        "id transcript_id chapter_index title start_seconds end_seconds source_type created_at updated_at".split()
    ),
    "transcript_issues": frozenset(
        "id audio_id transcript_id segment_id code severity evidence_json status closed_reason created_at updated_at".split()
    ),
    "agent_conversations": frozenset(
        "id title scope_json created_at updated_at".split()
    ),
    "agent_messages": frozenset(
        "id conversation_id role content run_id created_at".split()
    ),
    "agent_runs": frozenset(
        "id conversation_id user_message_id status scope_json retrieval_mode fallback_reason max_steps max_candidates max_transcript_characters token_budget error_message error_code created_at started_at finished_at updated_at".split()
    ),
    "agent_scope_members": frozenset("run_id audio_id public_id media_version".split()),
    "agent_run_steps": frozenset(
        "id run_id step_index kind status detail_json created_at".split()
    ),
    "agent_tool_calls": frozenset(
        "id run_id step_id tool_name arguments_json status error_message created_at output_json".split()
    ),
    "agent_citations": frozenset(
        "id run_id message_id audio_id transcript_id segment_id start_seconds end_seconds metadata_digest metadata_fields quote label created_at".split()
    ),
    "agent_operation_plans": frozenset(
        "id run_id status failure_policy target_audio_ids_json fingerprint summary error_message approved_at executed_at created_at updated_at".split()
    ),
    "agent_plan_sources": frozenset("plan_id audio_id revision_id".split()),
    "agent_operation_items": frozenset(
        "id plan_id item_index tool_name audio_id before_json after_json status error_message created_at updated_at".split()
    ),
    "agent_operation_audit_events": frozenset(
        "id plan_id event_type detail_json created_at".split()
    ),
    "mcp_audit_events": frozenset(
        "id tool_name status arguments_json scope_audio_count error_code created_at".split()
    ),
    "organization_runs": frozenset(
        "id status current_stage scope_json options_json target_count processed_count failed_count pending_review_count remote_characters error_message error_code created_at started_at finished_at updated_at".split()
    ),
    "organization_run_targets": frozenset(
        "media_version id run_id audio_id source_transcript_id status error_message created_at updated_at".split()
    ),
    "organization_run_steps": frozenset(
        "id run_id stage step_index status processed_count failed_count detail_json started_at finished_at updated_at".split()
    ),
    "organization_proposals": frozenset(
        "id run_id audio_id source_transcript_id source_segment_id kind status dedupe_key original_value_json proposed_value_json evidence_json rationale confidence decision_note decided_at applied_at created_at updated_at".split()
    ),
    "organization_audit_events": frozenset(
        "id run_id proposal_id audio_id event_type detail_json created_at".split()
    ),
}


def portable_options(table: str, value: dict) -> dict:
    """Retain only the decision and its public options, never dispatch configuration."""
    if table == "organization_runs":
        options = json.loads(value["options_json"])
        if not isinstance(options, dict):
            raise ValueError("Invalid organization options")
        keys = (
            "transcribe_missing",
            "generate_corrections",
            "generate_tags",
            "generate_description",
            "generate_chapters",
        )
        value["options_json"] = json.dumps(
            {
                k: options[k]
                for k in keys
                if k in options and isinstance(options[k], bool)
            }
        )
    if table == "agent_operation_items" and value["tool_name"] == "queue_transcription":
        value["after_json"] = json.dumps(
            {"task_type": "transcribe", "transcript_status": "pending"}
        )
    return value
