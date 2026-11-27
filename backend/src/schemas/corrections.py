from pydantic import BaseModel, ConfigDict, Field
from typing import Annotated
from pydantic import constr


class CorrectionOperation(BaseModel):
    model_config = ConfigDict(extra='forbid')
    op: str
    record_id: Annotated[str | None, constr(strip_whitespace=True, min_length=1, max_length=40)] = None
    new_date: Annotated[str | None, constr(strip_whitespace=True, min_length=10, max_length=10)] = None
    record_id_a: Annotated[str | None, constr(strip_whitespace=True, min_length=1, max_length=40)] = None
    record_id_b: Annotated[str | None, constr(strip_whitespace=True, min_length=1, max_length=40)] = None


class CorrectionCreate(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    note: Annotated[str | None, constr(max_length=500)] = None
    operations: list[CorrectionOperation] = Field(min_length=1, max_length=50)


class CorrectionSubmit(BaseModel):
    model_config = ConfigDict(extra='forbid')
    correction_ids: list[int] = Field(min_length=1, max_length=50)


class CorrectionInfo(BaseModel):
    id: int
    dataset_id: int
    status: str
    created_at: str
    submitted_at: str | None
    note: str | None
    operations: list[dict]
    base_revision: int
    snapshot_checksum: str
    applied_checksum: str | None
    fingerprint: str
    affected_days: list[str]
    return_reason: str | None


class CorrectionBatchResult(BaseModel):
    dataset_id: int
    revision: int
    checksum: str | None = None
    applied: list[dict]
    returned: list[dict]
