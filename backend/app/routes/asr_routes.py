from fastapi import APIRouter, Depends
from sqlmodel import Session

from ..db import get_session
from ..modules.transcript.admission import preview_upload
from ..schemas import UploadPreviewRequest
from ..response_schemas import AsrUploadPreview, ExternalPreprocessingResponse, AsrProbeResponse
from ..services import external_asr_service, asr_probe_service


router = APIRouter(prefix="/asr")


@router.get("/external-preprocessing", response_model=ExternalPreprocessingResponse)
def get_external_preprocessing_status():
    return external_asr_service.get_preprocessing_status()


@router.post("/preview", response_model=AsrUploadPreview)
def preview_asr(payload: UploadPreviewRequest, session: Session = Depends(get_session)):
    return preview_upload(session, payload)


@router.post("/probe", response_model=AsrProbeResponse)
async def probe_asr(session: Session = Depends(get_session)):
    return await asr_probe_service.probe_asr(session)
