"""Public fields in a downloaded conversation. Never forward live approval payloads."""

from typing import Any

from sqlmodel import Session, col, select

from ...db import id_values
from ...models import AgentRunStep, AgentToolCall


def _fields(row: dict, names: str) -> dict[str, Any]:
    return {key: row[key] for key in names.split() if key in row}


def _scope(scope: dict) -> dict:
    return _fields(
        scope,
        "kind audio_id audio_ids tag_id playlist_id library_root_id saved_view_id",
    )


def _message(row: dict) -> dict:
    result = _fields(row, "id conversation_id role content run_id created_at")
    result["citations"] = [
        _fields(
            citation,
            "id run_id message_id audio_id audio_title transcript_id segment_id "
            "start_seconds end_seconds label quote evidence_kind created_at",
        )
        for citation in row["citations"]
    ]
    return result


def _plan(plan: dict | None) -> dict | None:
    if not plan:
        return None
    result = _fields(
        plan,
        "id run_id status summary target_audio_ids approved_at executed_at created_at",
    )
    result["items"] = [
        _fields(item, "id plan_id item_index tool_name audio_id status")
        for item in plan["items"]
    ]
    return result


def conversation_export(session: Session, history: dict) -> dict:
    result = _fields(history, "id title created_at updated_at scope_audio_count")
    result["export_schema_version"] = 2
    scope = _scope(history["scope"])
    result["scope"] = scope
    result["scope_label"] = (
        f"#{scope['library_root_id']}"
        if scope["kind"] == "library_root"
        else history["scope_label"]
    )
    result["messages"] = [_message(message) for message in history["messages"]]
    runs = {}
    for row in history["runs"]:
        run = _fields(
            row,
            "id conversation_id user_message_id status retrieval_mode error_code "
            "created_at started_at finished_at updated_at",
        )
        run.update(
            scope=_scope(row["scope"]),
            operation_plan=_plan(row["operation_plan"]),
            steps=[],
            tool_calls=[],
        )
        runs[run["id"]] = run
    result["runs"] = list(runs.values())
    if not runs:
        return result
    # Leave tool arguments, outputs and exception text in the local audit only.
    for step in session.exec(
        select(AgentRunStep)
        .where(col(AgentRunStep.run_id).in_(id_values(runs)))
        .order_by(col(AgentRunStep.step_index))
    ):
        runs[step.run_id]["steps"].append(
            step.model_dump(
                include={"id", "run_id", "step_index", "kind", "status", "created_at"}
            )
        )
    for call in session.exec(
        select(AgentToolCall)
        .where(col(AgentToolCall.run_id).in_(id_values(runs)))
        .order_by(col(AgentToolCall.id))
    ):
        runs[call.run_id]["tool_calls"].append(
            call.model_dump(
                include={"id", "run_id", "step_id", "tool_name", "status", "created_at"}
            )
        )
    return result
