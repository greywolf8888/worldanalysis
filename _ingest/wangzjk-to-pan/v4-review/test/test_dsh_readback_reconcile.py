import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

try:
    from compression import zstd
except ImportError:
    zstd = None

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / '_tools'))

import dsh_readback_reconcile as reconcile


@unittest.skipIf(zstd is None, 'native DSH Zstandard transcript reader requires Python 3.14')
class ReadbackReconciliation(unittest.TestCase):
    TASK_ID = 'transfer-' + 'a' * 40 + '-scope'
    SESSION = 'session-00000000-0000-4000-8000-000000000005'
    STAMP = '2026-01-12T12:30:01Z'
    START_MS = 1768221001000

    def setUp(self):
        scratch = ROOT / '.runtime'
        scratch.mkdir(exist_ok=True)
        temporary = TemporaryDirectory(dir=scratch)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.task_path = f'{reconcile.TASKS}{self.TASK_ID}.json'
        self.receipt_path = f'{reconcile.RECEIPTS}{self.TASK_ID}.json'
        self.attempt_path = f'{reconcile.DISPATCHES}{self.TASK_ID}.attempt.json'
        self.accepted_path = f'{reconcile.DISPATCHES}{self.TASK_ID}.accepted.json'
        self.marker_path = f'{reconcile.DISPATCHES}{self.TASK_ID}.receipt-reconciled.json'
        self.lock_path = f'{reconcile.DISPATCHES}.active-dispatch.json'
        self.history_path = f'{reconcile.SESSIONS}/workspace/{self.SESSION}/session.v4.jsonl.zstd'
        request = {'path': f'_exchange/control/transfer-requests/transfer-{("a" * 40)}.json', 'sha256': '7' * 64}
        self.task = {
            'schema_version': 1, 'record_type': 'control_task', 'producer': 'codex-control', 'plan_version': 'V4',
            'task_id': self.TASK_ID, 'target_role': 'dedicated_dsh', 'state': 'ready', 'execution_allowed': False,
            'authorization_ref': None, 'receipt_path': self.receipt_path,
            'inputs': {'kind': reconcile.KIND, 'transfer_request_ref': request, 'item_rank': 1},
        }
        self.write(self.task_path, self.task)
        _, self.task_ref = reconcile.read_record(self.root, self.task_path)
        original_lock = {'taskId': self.TASK_ID, 'sha256': self.task_ref['sha256'], 'kind': reconcile.KIND,
                         'sessionId': self.SESSION, 'at': self.STAMP}
        self.write(self.lock_path, original_lock)
        self.write(self.attempt_path, {**original_lock, 'cursorBefore': 15})
        self.write(reconcile.BINDING, {'schema_version': 2, 'purpose': 'read_only_preflight', 'project_path': '.',
                                      'session_id': self.SESSION, 'workspace_id': '00000000-0000-4000-8000-000000000006'})
        self.receipt = {
            'schema_version': 1, 'record_type': 'dsh_receipt', 'plan_version': 'V4', 'producer': 'dsh',
            'task_id': self.TASK_ID, 'task_sha256': self.task_ref['sha256'], 'session_id': self.SESSION,
            'state': 'needs_followup', 'execution_allowed': False, 'cwd': str(self.root),
            'result': {reconcile.KIND: {'cloud_submissions': 0, 'observed_at': self.STAMP, 'transfer_request_ref': request}},
        }
        self.write(self.receipt_path, self.receipt)
        line = f'请在当前项目目录读取 {self.task_path}，核对 SHA-256 {self.task_ref["sha256"]}。'
        self.rows = [
            {'type': 'session', 'id': self.SESSION, 'cwd': str(self.root)},
            self.event(16, 'turn/start', {'turn': 4}),
            self.event(17, 'user/message', {'role': 'user', 'source': {'kind': 'user', 'rpcId': '00000000-0000-4000-8000-000000000010'},
                                           'content': [{'type': 'text', 'text': f'Worldanalysis 专用 DSH 只读交接 {self.TASK_ID}\n{line}\n'}]}),
            self.event(18, 'tool/call', {'turn': 4, 'name': 'ops_write_file', 'callId': 'fixture-write', 'arguments': json.dumps({
                'path': self.receipt_path, 'expectedRevision': 'absent', 'content': (self.root / self.receipt_path).read_text(encoding='utf-8')})}),
            self.event(19, 'tool/result', {'turn': 4, 'message': {'toolCallId': 'fixture-write', 'isError': False},
                                          'meta': {'opsOutcome': {'status': 'completed', 'complete': True, 'dryRun': False}}}),
            self.event(20, 'turn/end', {'turn': 4, 'reason': {'kind': 'completed'}}),
        ]
        self.write_history()

    def write(self, path, data):
        out = self.root / path
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes((json.dumps(data, ensure_ascii=False) + '\n').encode())

    def event(self, sequence, kind, data):
        return {'seq': sequence, 'time': self.START_MS + sequence, 'type': kind, 'data': data}

    def write_history(self):
        path = self.root / self.history_path
        path.parent.mkdir(parents=True, exist_ok=True)
        events = ''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in self.rows)
        path.write_bytes(zstd.compress(events.encode()))

    def test_records_distinct_reconciliation_without_touching_lock_or_originals(self):
        originals = (self.task_path, self.attempt_path, self.receipt_path, self.lock_path, self.history_path)
        before = [(self.root / path).read_bytes() for path in originals]
        self.assertIsNone(reconcile.reconciled_session(self.root, self.TASK_ID, self.task_ref))
        proposal = reconcile.inspect(self.root, self.TASK_ID)
        self.assertFalse((self.root / self.marker_path).exists())
        self.assertEqual(proposal['witness'], {'delivery_seq': 17, 'receipt_write_seq': 19, 'settled_seq': 20})
        self.assertEqual(reconcile.record(self.root, self.TASK_ID), proposal)
        self.assertEqual(reconcile.record(self.root, self.TASK_ID), proposal)
        self.assertEqual(reconcile.reconciled_session(self.root, self.TASK_ID, self.task_ref), self.SESSION)
        self.assertFalse((self.root / self.accepted_path).exists())
        self.assertEqual(before, [(self.root / path).read_bytes() for path in originals])

    def test_refuses_existing_ack_even_with_authentic_response(self):
        self.write(self.accepted_path, {'accepted': True})
        with self.assertRaisesRegex(ValueError, '已有宿主确认'):
            reconcile.record(self.root, self.TASK_ID)

    def test_archives_only_a_owned_dead_sender_after_exact_readback(self):
        from unittest.mock import patch

        lock, _ = reconcile.read_record(self.root, self.lock_path)
        attempt, _ = reconcile.read_record(self.root, self.attempt_path)
        owner = {'protocol': 2, 'pid': 1234, 'nonce': '00000000-0000-4000-8000-000000000013'}
        self.write(self.lock_path, {**lock, 'owner': owner})
        self.write(self.attempt_path, {**attempt, 'owner': owner})
        with patch.object(reconcile, 'sender_exited', return_value=False):
            self.assertEqual(reconcile.release_settled_lock(self.root, self.TASK_ID), 'sender_not_proven_exited')
        with patch.object(reconcile, 'sender_exited', return_value=True):
            with self.assertRaisesRegex(ValueError, '尚未对账'):
                reconcile.release_settled_lock(self.root, self.TASK_ID)
            reconcile.record(self.root, self.TASK_ID)
            self.assertEqual(reconcile.release_settled_lock(self.root, self.TASK_ID), 'archived_read_only_lock')
        self.assertFalse((self.root / self.lock_path).exists())
        archive = f'{reconcile.DISPATCHES}{self.TASK_ID}.released.{owner["nonce"]}.json'
        self.assertEqual(reconcile.read_record(self.root, archive)[0], {**lock, 'owner': owner})
        self.assertTrue((self.root / self.attempt_path).exists())

    def test_refuses_formal_task_and_retains_lock(self):
        frozen = (self.root / self.lock_path).read_bytes()
        self.task['execution_allowed'] = True
        self.write(self.task_path, self.task)
        with self.assertRaisesRegex(ValueError, '只读授权边界'):
            reconcile.record(self.root, self.TASK_ID)
        self.assertEqual((self.root / self.lock_path).read_bytes(), frozen)

    def test_preforward_crash_releases_task_only_when_no_attempt_or_receipt_exists(self):
        from unittest.mock import patch

        lock, _ = reconcile.read_record(self.root, self.lock_path)
        owner = {'protocol': 2, 'pid': 1234, 'nonce': '00000000-0000-4000-8000-000000000014'}
        self.write(self.lock_path, {**lock, 'owner': owner})
        with patch.object(reconcile, 'sender_exited', return_value=True):
            self.assertFalse(reconcile.release_unforwarded_lock(self.root, self.TASK_ID))
            (self.root / self.attempt_path).unlink()
            self.assertFalse(reconcile.release_unforwarded_lock(self.root, self.TASK_ID))
            (self.root / self.receipt_path).unlink()
            self.assertTrue(reconcile.release_unforwarded_lock(self.root, self.TASK_ID))
        self.assertFalse((self.root / self.lock_path).exists())
        self.assertEqual(reconcile.read_record(self.root, self.task_path)[1], self.task_ref)

    def test_refuses_claimed_cloud_write(self):
        self.receipt['result'][reconcile.KIND]['cloud_submissions'] = 1
        self.write(self.receipt_path, self.receipt)
        with self.assertRaisesRegex(ValueError, '零写入结果'):
            reconcile.inspect(self.root, self.TASK_ID)

    def test_refuses_ackless_receipt_without_matching_host_write(self):
        del self.rows[3]
        self.write_history()
        with self.assertRaisesRegex(ValueError, '尚未正常结案'):
            reconcile.record(self.root, self.TASK_ID)

    def test_refuses_incomplete_turn_and_dry_run(self):
        self.rows.pop()
        self.write_history()
        with self.assertRaisesRegex(ValueError, '无法从宿主持久记录'):
            reconcile.inspect(self.root, self.TASK_ID)
        self.rows.append(self.event(20, 'turn/end', {'turn': 4, 'reason': {'kind': 'completed'}}))
        self.rows[-2]['data']['meta']['opsOutcome']['dryRun'] = True
        self.write_history()
        with self.assertRaisesRegex(ValueError, '宿主真实写入'):
            reconcile.inspect(self.root, self.TASK_ID)

    def test_readback_consumers_reject_marker_after_receipt_change(self):
        reconcile.record(self.root, self.TASK_ID)
        self.receipt['state'] = 'ready_for_review'
        self.write(self.receipt_path, self.receipt)
        self.assertIsNone(reconcile.reconciled_session(self.root, self.TASK_ID, self.task_ref))

    def test_consumers_revalidate_underlying_host_transcript(self):
        reconcile.record(self.root, self.TASK_ID)
        self.rows[2]['data']['source'].pop('rpcId')
        self.write_history()
        self.assertIsNone(reconcile.reconciled_session(self.root, self.TASK_ID, self.task_ref))


if __name__ == '__main__':
    unittest.main()
