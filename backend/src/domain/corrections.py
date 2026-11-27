"""晨检读数更正单：在不改动读数本身的前提下挪动或对调记录日期。

更正单只允许两种操作：

- ``move``：把一条记录挪到新的晨检日期；
- ``swap``：对调两条记录的晨检日期。

湿度、口径和台账编号都随原记录保留，开单后只改变日期落点。
本模块同时负责界定受影响的差分训练样本，供增量重建与整本重训对账。
"""

import hashlib
import json
from copy import deepcopy
from datetime import date

from .inputs import ISO_DAY, normalize_rows, readings_by_day
from .model import training_pairs


MOVE = "move"
SWAP = "swap"
OPERATIONS = frozenset({MOVE, SWAP})
MAX_OPERATIONS = 50


def ledger_checksum(rows: list[dict]) -> str:
    encoded = json.dumps(rows, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def _parse_day(prefix: str, field: str, value) -> date:
    text = value.strip() if isinstance(value, str) else ""
    if not ISO_DAY.fullmatch(text):
        raise ValueError(f"{prefix}{field}须为有效的 YYYY-MM-DD 日期。")
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise ValueError(f"{prefix}{field}须为有效的公历日期。") from None


def validate_operations(rows: list[dict], operations: list[dict]) -> list[dict]:
    """校验更正单操作，返回带原日期的规范化操作，不改动台账。"""
    if not isinstance(operations, list) or not operations:
        raise ValueError("更正单至少包含一条挪动或对调操作。")
    if len(operations) > MAX_OPERATIONS:
        raise ValueError(f"一张更正单最多包含 {MAX_OPERATIONS} 条操作。")

    rows_by_id = {row["id"]: row for row in normalize_rows(rows)}
    occupied = {date.fromisoformat(row["date"]): row["id"] for row in rows_by_id.values()}
    assigned: dict[str, date] = {}
    canonical = []

    for index, operation in enumerate(operations, start=1):
        prefix = f"更正单第 {index} 条操作："
        if not isinstance(operation, dict):
            raise ValueError(f"{prefix}须为包含 op 的对象。")
        kind = operation.get("op")
        if kind not in OPERATIONS:
            raise ValueError(f"{prefix}op 只支持 move（挪动）或 swap（对调）。")

        if kind == MOVE:
            record_id = operation.get("record_id")
            if not isinstance(record_id, str) or not record_id.strip():
                raise ValueError(f"{prefix}缺少 record_id。")
            record_id = record_id.strip()
            record = rows_by_id.get(record_id)
            if record is None:
                raise ValueError(f"{prefix}台账中找不到记录 {record_id}。")
            if record_id in assigned:
                raise ValueError(f"{prefix}记录 {record_id} 在一张更正单中只能出现一次。")
            target = _parse_day(prefix, "new_date", operation.get("new_date"))
            from_day = date.fromisoformat(record["date"])
            if target == from_day:
                raise ValueError(f"{prefix}挪动后的日期与原日期相同，无需开单。")
            holder = occupied.get(target)
            if holder is not None and holder != record_id:
                raise ValueError(
                    f"{prefix}目标日期 {target.isoformat()} 已被记录 {holder} 占用，"
                    "请改用对调或更换落点。"
                )
            assigned[record_id] = target
            canonical.append({
                "op": MOVE,
                "record_id": record_id,
                "from_date": from_day.isoformat(),
                "new_date": target.isoformat(),
            })
        else:
            id_a = operation.get("record_id_a")
            id_b = operation.get("record_id_b")
            if not isinstance(id_a, str) or not id_a.strip() or not isinstance(id_b, str) or not id_b.strip():
                raise ValueError(f"{prefix}对调需要 record_id_a 与 record_id_b。")
            id_a, id_b = id_a.strip(), id_b.strip()
            if id_a == id_b:
                raise ValueError(f"{prefix}对调的两条记录不能相同。")
            missing = [identifier for identifier in (id_a, id_b) if identifier not in rows_by_id]
            if missing:
                raise ValueError(f"{prefix}台账中找不到记录 {', '.join(missing)}。")
            if id_a in assigned or id_b in assigned:
                raise ValueError(f"{prefix}记录在一张更正单中只能出现一次。")
            day_a = date.fromisoformat(rows_by_id[id_a]["date"])
            day_b = date.fromisoformat(rows_by_id[id_b]["date"])
            assigned[id_a] = day_b
            assigned[id_b] = day_a
            canonical.append({
                "op": SWAP,
                "record_id_a": id_a,
                "date_a": day_a.isoformat(),
                "record_id_b": id_b,
                "date_b": day_b.isoformat(),
            })

    # 复核整张单子的落点：改完后每天最多一条记录。
    final_dates = {date.fromisoformat(row["date"]): row["id"] for row in rows_by_id.values()}
    for record_id, target in assigned.items():
        final_dates[date.fromisoformat(rows_by_id[record_id]["date"])] = None
    for record_id, target in assigned.items():
        holder = final_dates.get(target)
        if holder is not None:
            raise ValueError(
                f"更正单落点冲突：{target.isoformat()} 改完后会同时挂着 {holder} 与 {record_id}，"
                "每天最多保留一条读数。"
            )
        final_dates[target] = record_id
    return canonical


def operation_dates(operations: list[dict]) -> set[str]:
    """一张更正单涉及的全部原日期与落点日期。"""
    days = set()
    for operation in operations:
        if operation["op"] == MOVE:
            days.update((operation["from_date"], operation["new_date"]))
        else:
            days.update((operation["date_a"], operation["date_b"]))
    return days


def apply_operations(rows: list[dict], operations: list[dict]) -> list[dict]:
    """按更正单生成新版台账，读数与口径随记录保留，再走一遍完整台账校验。"""
    canonical = validate_operations(rows, operations)
    rows_by_id = {row["id"]: deepcopy(row) for row in normalize_rows(rows)}
    for operation in canonical:
        if operation["op"] == MOVE:
            rows_by_id[operation["record_id"]]["date"] = operation["new_date"]
        else:
            rows_by_id[operation["record_id_a"]]["date"] = operation["date_b"]
            rows_by_id[operation["record_id_b"]]["date"] = operation["date_a"]
    return normalize_rows(list(rows_by_id.values()))


def slip_fingerprint(base_checksum: str, operations: list[dict]) -> str:
    payload = json.dumps(
        {"base_checksum": base_checksum, "operations": operations},
        ensure_ascii=False, sort_keys=True, allow_nan=False,
    ).encode()
    return hashlib.sha256(payload).hexdigest()


def affected_sample_days(base_rows: list[dict], corrected_rows: list[dict], order: int) -> list[int]:
    """返回两版台账间发生变化的差分训练样本目标日（公历序数）。

    样本以目标日标识：滞后自变量或目标差分任一不同、以及因缺测链变化而
    新增/消失的样本都计入。该集合之外的样本与原台账完全一致，无需重建。
    """
    base_pairs = {
        pair.day: (pair.lags, pair.change)
        for pair in training_pairs(readings_by_day(normalize_rows(base_rows)), order)
    }
    corrected_pairs = {
        pair.day: (pair.lags, pair.change)
        for pair in training_pairs(readings_by_day(normalize_rows(corrected_rows)), order)
    }
    changed = set(base_pairs) ^ set(corrected_pairs)
    changed.update(day for day in base_pairs.keys() & corrected_pairs.keys()
                   if base_pairs[day] != corrected_pairs[day])
    return sorted(changed)
