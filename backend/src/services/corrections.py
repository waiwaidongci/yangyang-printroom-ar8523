"""更正单的开单、提交与整单退回。

规则要点：

- 更正单只能挪动或对调读数，改完后每天最多一条；
- 开单时留存台账快照校验和与台账版本；提交时若版本或快照对不上，
  说明开单后原日期或落点被别的单子动过（哪怕改回原样），整单退回；
- 同批次提交的多张小单，只要涉及日期互不相涉就一起生效，即使它们
  影响同一个差分训练样本；
- 重试同一张已生效的更正单不重复增减样本，直接返回原单据。
"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.constants.workflow import CorrectionStatus
from src.domain.corrections import (
    affected_sample_days,
    apply_operations,
    ledger_checksum,
    operation_dates,
    slip_fingerprint,
    validate_operations,
)
from src.domain.reporting import iso_day
from src.models.correction import Correction
from src.models.dataset import Dataset
from src.utils.time import utc_stamp


def correction_info(correction: Correction) -> dict:
    return {
        'id': correction.id,
        'dataset_id': correction.dataset_id,
        'status': correction.status,
        'created_at': correction.created_at,
        'submitted_at': correction.submitted_at,
        'note': correction.note,
        'operations': correction.operations,
        'base_revision': correction.base_revision,
        'snapshot_checksum': correction.snapshot_checksum,
        'applied_checksum': correction.applied_checksum,
        'fingerprint': correction.fingerprint,
        'affected_days': [iso_day(day) for day in correction.affected_days] if correction.affected_days else [],
        'return_reason': correction.return_reason,
    }


def list_corrections(session: Session, dataset_id: int) -> list[dict]:
    statement = (
        select(Correction)
        .where(Correction.dataset_id == dataset_id)
        .order_by(Correction.id.desc())
        .limit(100)
    )
    return [correction_info(item) for item in session.scalars(statement)]


def get_correction(session: Session, correction_id: int) -> Correction:
    correction = session.get(Correction, correction_id)
    if correction is None:
        raise LookupError('找不到更正单')
    return correction


def open_correction(session: Session, dataset: Dataset, payload, actor) -> dict:
    raw_operations = [
        operation.model_dump(exclude_none=True) if hasattr(operation, 'model_dump') else operation
        for operation in payload.operations
    ]
    canonical = validate_operations(dataset.rows, raw_operations)
    snapshot = ledger_checksum(dataset.rows)
    fingerprint = slip_fingerprint(snapshot, canonical)

    duplicate = session.scalar(
        select(Correction).where(
            Correction.dataset_id == dataset.id, Correction.fingerprint == fingerprint,
        )
    )
    if duplicate is not None:
        return correction_info(duplicate)

    correction = Correction(
        dataset_id=dataset.id,
        created_by=actor.id,
        created_at=utc_stamp(),
        status=CorrectionStatus.OPEN,
        note=payload.note,
        operations=canonical,
        base_revision=dataset.revision,
        snapshot_checksum=snapshot,
        fingerprint=fingerprint,
    )
    session.add(correction)
    session.commit()
    session.refresh(correction)
    return correction_info(correction)


def _stale_reason(correction: Correction, dataset: Dataset) -> str | None:
    if correction.base_revision != dataset.revision:
        return (
            f'开单后台账已从第 {correction.base_revision} 版变更到第 {dataset.revision} 版，'
            '原日期或落点可能已被改动，更正单整单退回，请重新核对后开单。'
        )
    if correction.snapshot_checksum != ledger_checksum(dataset.rows):
        return '开单后台账记录已发生改动（即使改回原样也无法核对），更正单整单退回，请重新核对后开单。'
    return None


def _default_order() -> int:
    # 与 SPEC 默认差分滞后阶数保持一致，用于展示受影响样本范围。
    return 2


def submit_corrections(session: Session, dataset_id: int, correction_ids: list[int], actor) -> dict:
    dataset = session.get(Dataset, dataset_id)
    if dataset is None:
        raise LookupError('找不到来源台账')
    if not correction_ids:
        raise ValueError('请选择需要提交的更正单。')

    # 同批次内重复列出的单据只处理一次，避免重复计数。
    unique_ids = list(dict.fromkeys(correction_ids))
    slips = [get_correction(session, correction_id) for correction_id in unique_ids]
    for slip in slips:
        if slip.dataset_id != dataset_id:
            raise ValueError(f'更正单 {slip.id} 不属于该台账，不能一并提交。')

    # 已生效或已退回的单子不允许再次提交；重试已生效单子请走查询接口。
    for slip in slips:
        if slip.status == CorrectionStatus.APPLIED:
            raise ValueError(f'更正单 {slip.id} 已生效，重复提交不会再次增减样本。')
        if slip.status == CorrectionStatus.RETURNED:
            raise ValueError(f'更正单 {slip.id} 已整单退回，请重新开单。')

    # 完整性检查：原日期或落点被改动过的单据整单退回；
    # 退回单与其余单据日期必然相涉于原台账，但其余有效单仍可正常生效。
    fresh_slips = []
    returned = []
    stamp = utc_stamp()
    for slip in slips:
        reason = _stale_reason(slip, dataset)
        if reason is not None:
            slip.status = CorrectionStatus.RETURNED
            slip.return_reason = reason
            slip.submitted_at = stamp
            returned.append({'id': slip.id, 'reason': reason})
        else:
            fresh_slips.append(slip)

    if not fresh_slips:
        session.commit()
        return {
            'dataset_id': dataset_id,
            'revision': dataset.revision,
            'applied': [],
            'returned': returned,
        }

    # 同批次各单涉及日期必须互不相涉；落在同一个差分样本上不冲突。
    seen_days: set[str] = set()
    for slip in fresh_slips:
        days = operation_dates(slip.operations)
        overlap = sorted(seen_days & days)
        if overlap:
            raise ValueError(
                f'更正单 {slip.id} 与同批次其他单据共用日期 {", ".join(overlap)}，'
                '请拆开后分别提交。'
            )
        seen_days.update(days)

    current_rows = dataset.rows
    base_rows = current_rows  # 批次共同原台账：受影响样本一律相对它判定，
    # 这样同批次两张单子即使顺序应用，也能识别出共同影响的差分样本。
    applied = []
    for slip in fresh_slips:
        corrected_rows = apply_operations(current_rows, slip.operations)
        affected = affected_sample_days(base_rows, corrected_rows, _default_order())
        new_checksum = ledger_checksum(corrected_rows)
        current_rows = corrected_rows
        slip.status = CorrectionStatus.APPLIED
        slip.submitted_at = stamp
        slip.applied_checksum = new_checksum
        slip.affected_days = affected
        applied.append({'id': slip.id, 'affected_days': [iso_day(day) for day in affected]})

    dataset.rows = current_rows
    dataset.checksum = ledger_checksum(current_rows)
    dataset.revision += 1
    session.commit()
    return {
        'dataset_id': dataset_id,
        'revision': dataset.revision,
        'checksum': dataset.checksum,
        'applied': applied,
        'returned': returned,
    }
