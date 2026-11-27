from sqlalchemy import JSON, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from src.config.database import Base


class Correction(Base):
    __tablename__ = 'corrections'

    id: Mapped[int] = mapped_column(primary_key=True)
    dataset_id: Mapped[int] = mapped_column(ForeignKey('datasets.id'), index=True)
    created_by: Mapped[int] = mapped_column(ForeignKey('accounts.id'))
    created_at: Mapped[str] = mapped_column(String(32))
    submitted_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(16), index=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    operations: Mapped[list] = mapped_column(JSON)
    base_revision: Mapped[int]
    snapshot_checksum: Mapped[str] = mapped_column(String(64))
    applied_checksum: Mapped[str | None] = mapped_column(String(64), nullable=True)
    fingerprint: Mapped[str] = mapped_column(String(64), index=True)
    affected_days: Mapped[list | None] = mapped_column(JSON, nullable=True)
    return_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
