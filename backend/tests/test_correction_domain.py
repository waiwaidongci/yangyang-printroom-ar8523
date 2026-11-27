"""更正单领域规则测试：挪动/对调、每天一条、增量样本与整本重训等价。

直接运行：
    PYTHONPATH=src python3 tests/test_correction_domain.py
"""

import unittest
from copy import deepcopy
from datetime import date

from src.domain.corrections import (
    affected_sample_days,
    apply_operations,
    ledger_checksum,
    operation_dates,
    slip_fingerprint,
    validate_operations,
)
from src.domain.evaluation import rebuild_training_pairs
from src.domain.fixtures import demo_rows
from src.domain.inputs import normalize_rows, readings_by_day
from src.domain.model import training_pairs
from src.domain.project import analyze, analyze_incremental


def row(rows, identifier):
    return next(item for item in rows if item["id"] == identifier)


def move(identifier, target):
    return {"op": "move", "record_id": identifier, "new_date": target}


def swap(id_a, id_b):
    return {"op": "swap", "record_id_a": id_a, "record_id_b": id_b}


class CorrectionOperationTests(unittest.TestCase):
    def setUp(self):
        self.rows = normalize_rows(demo_rows())

    def test_move_relocates_reading_without_touching_value(self):
        # 11 月 12 日原本缺测，把 11 月 13 日的补测读数挪到 11 月 12 日。
        source = row(self.rows, "BF-20261113")
        corrected = apply_operations(self.rows, [move("BF-20261113", "2026-11-12")])
        moved = row(corrected, "BF-20261113")
        self.assertEqual(moved["date"], "2026-11-12")
        self.assertEqual(moved["humidity_pct"], source["humidity_pct"])
        self.assertEqual(moved["reading_type"], source["reading_type"])
        # 读数本身不改变，只是换了落点；台账条数不变。
        self.assertEqual(len(corrected), len(self.rows))
        dates = [item["date"] for item in corrected]
        self.assertEqual(len(dates), len(set(dates)))

    def test_swap_exchanges_dates_but_keeps_readings_attached_to_records(self):
        a, b = row(self.rows, "BF-20261120"), row(self.rows, "BF-20261121")
        corrected = apply_operations(self.rows, [swap("BF-20261120", "BF-20261121")])
        self.assertEqual(row(corrected, "BF-20261120")["date"], b["date"])
        self.assertEqual(row(corrected, "BF-20261121")["date"], a["date"])
        self.assertEqual(row(corrected, "BF-20261120")["humidity_pct"], a["humidity_pct"])
        self.assertEqual(row(corrected, "BF-20261121")["humidity_pct"], b["humidity_pct"])

    def test_each_day_keeps_at_most_one_reading_after_correction(self):
        # 挪到已被占用的日期应拒绝。
        with self.assertRaisesRegex(ValueError, "占用"):
            validate_operations(self.rows, [move("BF-20261113", "2026-11-14")])
        # 一张单子里同一条记录出现两次也拒绝。
        with self.assertRaisesRegex(ValueError, "只能出现一次"):
            validate_operations(self.rows, [
                move("BF-20261113", "2026-11-12"),
                swap("BF-20261113", "BF-20261114"),
            ])
        # 空单、未知操作、未知记录都拒绝。
        with self.assertRaises(ValueError):
            validate_operations(self.rows, [])
        with self.assertRaises(ValueError):
            validate_operations(self.rows, [{"op": "delete", "record_id": "BF-20261113"}])
        with self.assertRaisesRegex(ValueError, "找不到记录"):
            validate_operations(self.rows, [move("BF-19990101", "2026-11-12")])
        with self.assertRaisesRegex(ValueError, "无需开单"):
            validate_operations(self.rows, [move("BF-20261113", "2026-11-13")])

    def test_multiple_operations_with_disjoint_dates_apply_together(self):
        corrected = apply_operations(self.rows, [
            move("BF-20261113", "2026-11-12"),
            swap("BF-20261120", "BF-20261121"),
        ])
        self.assertEqual(row(corrected, "BF-20261113")["date"], "2026-11-12")
        self.assertEqual(row(corrected, "BF-20261120")["date"], "2026-11-21")
        self.assertEqual(len({item["date"] for item in corrected}), len(corrected))

    def test_affected_samples_are_limited_to_changed_target_days(self):
        corrected = apply_operations(self.rows, [move("BF-20261113", "2026-11-12")])
        changed = set(affected_sample_days(self.rows, corrected, order=2))
        base_pairs = {pair.day for pair in training_pairs(readings_by_day(self.rows), 2)}
        new_pairs = {pair.day for pair in training_pairs(readings_by_day(corrected), 2)}
        # 变化集合覆盖新增、消失与内容改变的样本。
        self.assertEqual(changed, base_pairs ^ new_pairs
                         | {day for day in base_pairs & new_pairs
                            if _pair_tuple(self.rows, day) != _pair_tuple(corrected, day)})
        # 远离落点的样本（11 月 1 日）不受影响。
        untouched = date(2026, 11, 1).toordinal()
        if untouched in base_pairs:
            self.assertNotIn(untouched, changed)

    def test_rebuilding_only_affected_samples_matches_full_rollback(self):
        order = 2
        corrected = apply_operations(self.rows, [move("BF-20261113", "2026-11-12")])
        base_readings = readings_by_day(self.rows)
        new_readings = readings_by_day(corrected)

        # 增量样本集：受影响目标日重建，其余样本原样复用。
        base_pairs = training_pairs(base_readings, order)
        changed = set(affected_sample_days(self.rows, corrected, order))
        incremental_pairs = rebuild_training_pairs(base_pairs, new_readings, order, changed)
        full_pairs = training_pairs(new_readings, order)
        self.assertEqual(incremental_pairs, full_pairs)
        self.assertLess(len(changed), len(full_pairs))  # 确实只动了一小部分样本

        # 用增量样本集运行的完整结果与新版台账整本重训逐字节一致。
        settings = {}
        incremental_result = analyze_incremental(self.rows, corrected, settings)
        full_result = analyze(corrected, settings)
        self.assertEqual(incremental_result, full_result)

        # 滚动回测与预报所有表格一致。
        self.assertEqual(
            [table["rows"] for table in incremental_result["tables"]],
            [table["rows"] for table in full_result["tables"]],
        )

    def test_unaffected_pair_objects_are_reused_unchanged(self):
        order = 2
        corrected = apply_operations(self.rows, [move("BF-20261113", "2026-11-12")])
        base_pairs = training_pairs(readings_by_day(self.rows), order)
        changed = set(affected_sample_days(self.rows, corrected, order))
        rebuilt = rebuild_training_pairs(
            base_pairs, readings_by_day(corrected), order, changed,
        )
        reused = {pair.day: pair for pair in base_pairs if pair.day not in changed}
        rebuilt_by_day = {pair.day: pair for pair in rebuilt}
        for day, pair in reused.items():
            self.assertIs(rebuilt_by_day[day], pair)  # 未受影响样本对象原样复用

    def test_forecast_uses_corrected_ledger_and_full_refit_agrees(self):
        corrected = apply_operations(self.rows, [move("BF-20261113", "2026-11-12")])
        base_result = analyze(self.rows, {})
        corrected_result = analyze(corrected, {})
        self.assertNotEqual(
            base_result["tables"][0]["rows"], corrected_result["tables"][0]["rows"]
        )
        # 修正后 11 月 12 日不再缺测，末段连续性改善，预报全部可计算。
        statuses = {row_["date"]: row_["status"] for row_ in corrected_result["tables"][0]["rows"]}
        self.assertTrue(all(status == "已预报" for status in statuses.values()))

    def test_fingerprint_is_stable_for_same_slip_and_distinct_otherwise(self):
        operations = validate_operations(self.rows, [move("BF-20261113", "2026-11-12")])
        checksum = ledger_checksum(self.rows)
        fp = slip_fingerprint(checksum, operations)
        self.assertEqual(fp, slip_fingerprint(checksum, deepcopy(operations)))
        self.assertNotEqual(
            fp,
            slip_fingerprint(checksum, validate_operations(
                self.rows, [move("BF-20261114", "2026-11-12")])),
        )

    def test_operation_dates_cover_origin_and_landing(self):
        operations = validate_operations(self.rows, [
            move("BF-20261113", "2026-11-12"),
            swap("BF-20261120", "BF-20261121"),
        ])
        self.assertEqual(
            operation_dates(operations),
            {"2026-11-12", "2026-11-13", "2026-11-20", "2026-11-21"},
        )


def _pair_tuple(rows, day):
    pairs = {pair.day: (pair.lags, pair.change) for pair in training_pairs(readings_by_day(rows), 2)}
    return pairs[day]


if __name__ == "__main__":
    unittest.main(verbosity=2)
