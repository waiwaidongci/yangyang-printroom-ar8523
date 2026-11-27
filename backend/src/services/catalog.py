from sqlalchemy import select

from src.domain.corrections import ledger_checksum
from src.domain.project import normalize_rows, SPEC
from src.models.dataset import Dataset
from src.utils.csv_files import read_rows


def overview(dataset):
    return {'id': dataset.id, 'name': dataset.name, 'checksum': dataset.checksum,
            'count': len(dataset.rows), 'revision': getattr(dataset, 'revision', 1)}


def list_datasets(session):
    return [overview(dataset) for dataset in session.scalars(select(Dataset).order_by(Dataset.id.desc()))]


def get_dataset(session, dataset_id):
    dataset = session.get(Dataset, dataset_id)
    if dataset is None:
        raise LookupError('找不到来源台账')
    return dataset


def add_dataset(session, name, rows, owner):
    normalized = normalize_rows(rows)
    dataset = Dataset(name=name, rows=normalized, checksum=ledger_checksum(normalized),
                      created_by=owner, revision=1)
    session.add(dataset)
    session.flush()
    return dataset


def import_dataset(session, payload, owner):
    dataset = add_dataset(session, payload.name, read_rows(payload.csv, SPEC['columns']), owner)
    session.commit()
    return overview(dataset)
