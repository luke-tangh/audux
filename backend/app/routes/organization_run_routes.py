from fastapi import APIRouter, Depends, Query
from sqlmodel import Session

from ..db import get_session
from ..response_schemas import (
    OrganizationDeletionPreview,
    OrganizationProposalResponse,
    OrganizationProposalPage,
    OrganizationFailurePage,
    OrganizationRunResponse,
    OrganizationPreviewResponse,
    OkResponse,
)
from ..schemas import (
    ConfirmedOrganizationRun,
    DeleteRequest,
    OrganizationProposalDecision,
    OrganizationRunApply,
    OrganizationRunCreate,
)
from ..services import deletion_preview, organization_run_service


router = APIRouter()


@router.get("/organization-runs", response_model=list[OrganizationRunResponse])
def list_organization_runs(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_session),
):
    return organization_run_service.list_runs(session, limit, offset)


@router.post("/organization-runs/preview", response_model=OrganizationPreviewResponse)
def preview_run(payload: OrganizationRunCreate, session: Session = Depends(get_session)):
    return organization_run_service.preview_run(session, payload)


@router.post("/organization-runs/{run_id}/retry-preview", response_model=OrganizationPreviewResponse)
def preview_retry(run_id: int, session: Session = Depends(get_session)):
    return organization_run_service.preview_retry(session, run_id)


@router.get("/organization-runs/{run_id}/deletion-preview", response_model=OrganizationDeletionPreview)
def preview_delete_run(run_id: int, session: Session = Depends(get_session)):
    return deletion_preview.organization(session, run_id)


@router.delete("/organization-runs/{run_id}", response_model=OkResponse)
def delete_run(run_id: int, payload: DeleteRequest, confirm: bool = False, session: Session = Depends(get_session)):
    return organization_run_service.delete_run(
        session, run_id, confirm=confirm, expected_revision=payload.expected_revision,
    )


@router.post("/organization-runs", response_model=OrganizationRunResponse)
def create_organization_run(
    payload: ConfirmedOrganizationRun,
    overview: bool = False,
    session: Session = Depends(get_session),
):
    return organization_run_service.create_run(session, payload, overview=overview)


@router.get("/organization-runs/{run_id}", response_model=OrganizationRunResponse)
def get_organization_run(run_id: int, overview: bool = False, session: Session = Depends(get_session)):
    return organization_run_service.get_run(session, run_id, overview=overview)


@router.get(
    "/organization-runs/{run_id}/status", response_model=OrganizationRunResponse,
    response_model_exclude_unset=True,
)
def get_organization_run_status(run_id: int, session: Session = Depends(get_session)):
    return organization_run_service.get_run_status(session, run_id)


@router.get("/organization-runs/{run_id}/failures", response_model=OrganizationFailurePage)
def list_failed_targets(
    run_id: int, limit: int = Query(default=50, ge=1, le=50),
    offset: int = Query(default=0, ge=0), session: Session = Depends(get_session),
):
    return organization_run_service.list_failures(session, run_id, limit, offset)


@router.get("/organization-runs/{run_id}/proposals", response_model=OrganizationProposalPage)
def list_run_proposals(
    run_id: int, limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0), session: Session = Depends(get_session),
):
    return organization_run_service.list_proposals(session, run_id, limit, offset)


@router.post(
    "/organization-runs/{run_id}/cancel",
    response_model=OrganizationRunResponse,
)
def cancel_organization_run(run_id: int, expected_attempt: int = Query(ge=1), overview: bool = False, session: Session = Depends(get_session)):
    return organization_run_service.cancel_run(session, run_id, expected_attempt=expected_attempt, overview=overview)


@router.post(
    "/organization-runs/{run_id}/retry",
    response_model=OrganizationRunResponse,
)
def retry_organization_run(run_id: int, fingerprint: str = Query(pattern=r"^[0-9a-f]{64}$"), overview: bool = False, session: Session = Depends(get_session)):
    return organization_run_service.retry_run(session, run_id, overview=overview, fingerprint=fingerprint)


@router.patch(
    "/organization-proposals/{proposal_id}",
    response_model=OrganizationProposalResponse,
)
def decide_organization_proposal(
    proposal_id: int,
    payload: OrganizationProposalDecision,
    session: Session = Depends(get_session),
):
    return organization_run_service.decide_proposal(
        session,
        proposal_id,
        payload,
    )


@router.post(
    "/organization-runs/{run_id}/apply",
    response_model=OrganizationRunResponse,
)
def apply_organization_run(
    run_id: int,
    payload: OrganizationRunApply,
    overview: bool = False,
    session: Session = Depends(get_session),
):
    return organization_run_service.apply_run(session, run_id, payload, overview=overview)
