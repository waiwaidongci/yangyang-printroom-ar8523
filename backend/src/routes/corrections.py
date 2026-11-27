from fastapi import APIRouter

from src.controllers.dependencies import Actor, Db, Writer
from src.schemas.corrections import (
    CorrectionBatchResult,
    CorrectionCreate,
    CorrectionInfo,
    CorrectionSubmit,
)
from src.services import corrections
from src.services.catalog import get_dataset

router = APIRouter(prefix='/datasets/{dataset_id}/corrections')


@router.get('', response_model=list[CorrectionInfo])
def list_all(dataset_id: int, session: Db, actor: Actor):
    get_dataset(session, dataset_id)
    return corrections.list_corrections(session, dataset_id)


@router.post('', response_model=CorrectionInfo, status_code=201)
def open_slip(dataset_id: int, payload: CorrectionCreate, session: Db, actor: Writer):
    dataset = get_dataset(session, dataset_id)
    return corrections.open_correction(session, dataset, payload, actor)


@router.get('/{correction_id}', response_model=CorrectionInfo)
def detail(dataset_id: int, correction_id: int, session: Db, actor: Actor):
    get_dataset(session, dataset_id)
    correction = corrections.get_correction(session, correction_id)
    if correction.dataset_id != dataset_id:
        raise LookupError('找不到更正单')
    return corrections.correction_info(correction)


@router.post('/submit', response_model=CorrectionBatchResult)
def submit(dataset_id: int, payload: CorrectionSubmit, session: Db, actor: Writer):
    get_dataset(session, dataset_id)
    return corrections.submit_corrections(session, dataset_id, payload.correction_ids, actor)
