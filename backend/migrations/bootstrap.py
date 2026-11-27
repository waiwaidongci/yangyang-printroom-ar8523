from sqlalchemy import inspect, text

from src.config.database import Base, engine
from src.models import account, correction, dataset, review, run  # noqa: F401


def bootstrap():
    Base.metadata.create_all(engine)
    _apply_incremental_columns(engine)


def _apply_incremental_columns(engine):
    """为已有 SQLite 台账补齐更正功能引入的版本列，可重复执行。"""
    inspector = inspect(engine)
    tables = inspector.get_table_names()
    additions = {
        'datasets': [('revision', 'INTEGER NOT NULL DEFAULT 1')],
        'analysis_runs': [('dataset_revision', 'INTEGER')],
    }
    with engine.begin() as connection:
        for table, columns in additions.items():
            if table not in tables:
                continue
            existing = {column['name'] for column in inspector.get_columns(table)}
            for name, ddl in columns:
                if name not in existing:
                    connection.execute(text(f'ALTER TABLE {table} ADD COLUMN {name} {ddl}'))
