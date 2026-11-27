"""更正单服务与 HTTP 接口测试。

使用独立临时 SQLite 库，不依赖 docker。直接运行：
    PYTHONPATH=src python3 tests/test_correction_api.py
"""

import os
import tempfile
import unittest

from src.constants.workflow import CorrectionStatus, Role


class CorrectionApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        os.environ['DATABASE_URL'] = f"sqlite:///{cls._tmp.name}/correction-test.db"
        os.environ['SEED_DEMO'] = 'false'

        from fastapi.testclient import TestClient
        from migrations.bootstrap import bootstrap
        from src.config.database import Session
        from src.main import app
        from src.models.account import Account
        from src.utils.security import hash_password, token_for

        bootstrap()
        with Session.begin() as session:
            accounts = {}
            for role in Role:
                account = Account(email=f'{role.value}-api@test.local', role=role,
                                  password_hash=hash_password('pw-123456'))
                session.add(account)
                session.flush()
                accounts[role] = account.id
            cls.accounts = accounts
        cls.Session = Session
        cls.client = TestClient(app)
        cls.tokens = {role: token_for(account_id) for role, account_id in accounts.items()}

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def setUp(self):
        # 每个用例使用独立台账，互不干扰。
        from src.domain.fixtures import demo_rows
        from src.services.catalog import add_dataset
        with self.Session.begin() as session:
            dataset = add_dataset(session, f'更正单测试台账-{self.id()}', demo_rows(),
                                  self.accounts[Role.ADMIN])
            self.dataset_id = dataset.id

    def _headers(self, role=Role.ANALYST):
        return {'Authorization': f"Bearer {self.tokens[role]}"}

    def _open(self, operations, role=Role.ANALYST, note=None):
        return self.client.post(
            f'/api/datasets/{self.dataset_id}/corrections',
            json={'operations': operations, 'note': note},
            headers=self._headers(role),
        )

    def _submit(self, correction_ids):
        return self.client.post(
            f'/api/datasets/{self.dataset_id}/corrections/submit',
            json={'correction_ids': correction_ids},
            headers=self._headers(),
        )

    def _get(self, correction_id, role=Role.ANALYST):
        return self.client.get(
            f'/api/datasets/{self.dataset_id}/corrections/{correction_id}',
            headers=self._headers(role),
        )

    def test_viewer_cannot_open_correction(self):
        response = self._open(
            [{'op': 'move', 'record_id': 'BF-20261113', 'new_date': '2026-11-12'}],
            role=Role.VIEWER,
        )
        self.assertEqual(response.status_code, 403)

    def test_open_then_submit_moves_landing_and_bumps_revision(self):
        response = self._open([{'op': 'move', 'record_id': 'BF-20261113', 'new_date': '2026-11-12'}],
                              note='晨检读数抄错日期')
        self.assertEqual(response.status_code, 201, response.text)
        slip = response.json()
        self.assertEqual(slip['status'], CorrectionStatus.OPEN)
        self.assertEqual(slip['base_revision'], 1)
        self.assertEqual(slip['note'], '晨检读数抄错日期')

        submitted = self._submit([slip['id']])
        self.assertEqual(submitted.status_code, 200, submitted.text)
        body = submitted.json()
        self.assertEqual(body['revision'], 2)
        self.assertEqual(len(body['applied']), 1)
        self.assertTrue(body['applied'][0]['affected_days'])
        self.assertEqual(body['returned'], [])

        detail = self._get(slip['id'], Role.ADMIN).json()
        self.assertEqual(detail['status'], CorrectionStatus.APPLIED)
        self.assertIsNotNone(detail['applied_checksum'])

        dataset = self.client.get(
            f'/api/datasets/{self.dataset_id}?limit=200', headers=self._headers(),
        ).json()
        self.assertEqual(dataset['revision'], 2)
        moved = next(item for item in dataset['rows'] if item['id'] == 'BF-20261113')
        self.assertEqual(moved['date'], '2026-11-12')

    def test_retry_same_slip_does_not_duplicate_or_reapply(self):
        operations = [{'op': 'move', 'record_id': 'BF-20261114', 'new_date': '2026-10-28'}]
        first = self._open(operations)
        self.assertEqual(first.status_code, 201, first.text)
        slip_id = first.json()['id']
        again = self._open(operations)
        self.assertEqual(again.status_code, 201, again.text)
        self.assertEqual(again.json()['id'], slip_id)  # 同指纹复用，不重复开单

        self.assertEqual(self._submit([slip_id]).status_code, 200)
        retry = self._submit([slip_id])
        self.assertEqual(retry.status_code, 422)
        self.assertIn('已生效', retry.json()['detail'])

        listing = self.client.get(
            f'/api/datasets/{self.dataset_id}/corrections', headers=self._headers(),
        ).json()
        self.assertEqual(sum(item['id'] == slip_id for item in listing), 1)

    def test_stale_slip_is_returned_whole_even_when_restored_to_original(self):
        # A、B 涉及日期互不相涉，但先提交 B 会让台账版本前进，A 随即整单退回。
        slip_a = self._open([{'op': 'move', 'record_id': 'BF-20261027', 'new_date': '2026-10-29'}]).json()
        slip_b = self._open([{'op': 'move', 'record_id': 'BF-20261108', 'new_date': '2026-11-12'}]).json()
        result = self._submit([slip_b['id']])
        self.assertEqual(result.status_code, 200, result.text)

        returned = self._submit([slip_a['id']]).json()
        self.assertEqual(returned['applied'], [])
        self.assertEqual(len(returned['returned']), 1)
        self.assertEqual(returned['returned'][0]['id'], slip_a['id'])

        detail = self._get(slip_a['id']).json()
        self.assertEqual(detail['status'], CorrectionStatus.RETURNED)
        self.assertIn('整单退回', detail['return_reason'])
        # 退回的单子不能再次提交。
        self.assertEqual(self._submit([slip_a['id']]).status_code, 422)

        # 即使后续单据把改动改回原样（把已挪记录挪回原日期），旧单仍然是退回状态。
        slip_c = self._open([{'op': 'move', 'record_id': 'BF-20261108',
                              'new_date': '2026-11-08'}])
        self.assertEqual(slip_c.status_code, 201, slip_c.text)
        self._submit([slip_c.json()['id']])
        self.assertEqual(self._get(slip_a['id']).json()['status'], CorrectionStatus.RETURNED)

    def test_disjoint_dates_in_same_batch_apply_even_when_samples_overlap(self):
        # 两单落点相邻（10-28、10-29 缺测日），挪动的记录也相邻，
        # 二阶滞后窗口必然让两单影响到同一个差分训练样本。
        slip_c = self._open([{'op': 'move', 'record_id': 'BF-20261026', 'new_date': '2026-10-28'}])
        slip_d = self._open([{'op': 'move', 'record_id': 'BF-20261027', 'new_date': '2026-10-29'}])
        self.assertEqual(slip_c.status_code, 201, slip_c.text)
        self.assertEqual(slip_d.status_code, 201, slip_d.text)
        body = self._submit([slip_c.json()['id'], slip_d.json()['id']]).json()
        self.assertEqual(len(body['applied']), 2)
        self.assertEqual(body['returned'], [])
        # 两张单子标注的受影响样本日允许重叠（同一个差分样本）。
        affected = [set(item['affected_days']) for item in body['applied']]
        self.assertTrue(affected[0] & affected[1])

    def test_overlapping_dates_in_same_batch_are_rejected(self):
        # 两张单子各自开单时都合法（8-07、9-13 是缺测日），
        # 但同批次提交时共同引用了 2026-08-09，按“日期互不相涉”要求整批拒绝。
        slip_e = self._open([{'op': 'swap', 'record_id_a': 'BF-20260809',
                              'record_id_b': 'BF-20260810'}])
        self.assertEqual(slip_e.status_code, 201, slip_e.text)
        slip_f = self._open([{'op': 'move', 'record_id': 'BF-20260809',
                              'new_date': '2026-08-07'}])
        self.assertEqual(slip_f.status_code, 201, slip_f.text)
        response = self._submit([slip_e.json()['id'], slip_f.json()['id']])
        self.assertEqual(response.status_code, 422)
        self.assertIn('共用日期', response.json()['detail'])
        # 整批拒绝，台账版本不变、两张单仍为待提交。
        dataset = self.client.get(
            f'/api/datasets/{self.dataset_id}', headers=self._headers(),
        ).json()
        self.assertEqual(dataset['revision'], 1)
        self.assertEqual(self._get(slip_e.json()['id']).json()['status'], CorrectionStatus.OPEN)

    def test_new_run_records_corrected_revision_and_recomputes_full_ledger(self):
        opened = self._open([{'op': 'move', 'record_id': 'BF-20261113', 'new_date': '2026-11-12'}]).json()
        self._submit([opened['id']])

        run = self.client.post(
            '/api/runs',
            json={'label': '更正后运行', 'dataset_id': self.dataset_id, 'settings': {}},
            headers=self._headers(),
        )
        self.assertEqual(run.status_code, 201, run.text)
        info = run.json()
        self.assertEqual(info['dataset_revision'], 2)
        detail = self.client.get(
            f'/api/runs/{info["id"]}', headers=self._headers(),
        ).json()
        self.assertEqual(detail['status'], 'completed')
        forecast_rows = detail['result']['tables'][0]['rows']
        self.assertTrue(all(row_['status'] == '已预报' for row_ in forecast_rows))

    def test_mixed_batch_returns_stale_but_applies_fresh_slips(self):
        # A 先开；B 先单独提交推进版本，使 A 过期；再把 A 与新的 C 同批提交。
        slip_a = self._open([{'op': 'move', 'record_id': 'BF-20261026', 'new_date': '2026-10-28'}]).json()
        slip_b = self._open([{'op': 'move', 'record_id': 'BF-20261108', 'new_date': '2026-11-12'}]).json()
        self._submit([slip_b['id']])
        # C 与 A 日期互不相涉，且基于新版本开出，仍然有效。
        slip_c = self._open([{'op': 'swap', 'record_id_a': 'BF-20260809',
                              'record_id_b': 'BF-20260810'}]).json()
        body = self._submit([slip_a['id'], slip_c['id']]).json()
        self.assertEqual([item['id'] for item in body['returned']], [slip_a['id']])
        self.assertEqual([item['id'] for item in body['applied']], [slip_c['id']])
        self.assertEqual(body['revision'], 3)  # 初始 1 + B + C
        self.assertEqual(self._get(slip_a['id']).json()['status'], CorrectionStatus.RETURNED)
        self.assertEqual(self._get(slip_c['id']).json()['status'], CorrectionStatus.APPLIED)

    def test_duplicate_ids_in_one_batch_are_deduplicated(self):
        opened = self._open([{'op': 'move', 'record_id': 'BF-20261113', 'new_date': '2026-11-12'}]).json()
        body = self._submit([opened['id'], opened['id']]).json()
        self.assertEqual(len(body['applied']), 1)
        self.assertEqual(body['applied'][0]['id'], opened['id'])

    def test_invalid_operations_return_chinese_error_and_keep_ledger_intact(self):
        bad = self._open([{'op': 'move', 'record_id': 'BF-20261113', 'new_date': '2026-11-14'}])
        self.assertEqual(bad.status_code, 422)
        self.assertIn('占用', bad.json()['detail'])
        before = self.client.get(
            f'/api/datasets/{self.dataset_id}', headers=self._headers(),
        ).json()
        self.assertEqual(before['revision'], 1)


if __name__ == '__main__':
    unittest.main(verbosity=2)
