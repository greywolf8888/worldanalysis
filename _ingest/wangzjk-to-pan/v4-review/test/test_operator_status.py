from email.message import Message
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from operator_status import REVIEW_PROGRESS, REVIEW_RUN_ID, REVIEW_STAGES, latest_batch, review_progress
from server import Handler
from transfer_requests import ACTIONS, REQUESTS, publish_record, read_record


class OperatorStatusTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name).resolve()
        self.local = Mock()

    def request(self, identity, at):
        request = 'transfer-' + identity * 40
        publish_record(self.workspace, REQUESTS, request, {
            'record_id': request, 'record_type': 'transfer_request', 'producer': 'codex-control',
            'observed_at': at, 'items': [{}, {}],
        })
        return request

    def test_latest_uses_the_saved_request_time_and_proven_receipts(self):
        current = self.request('a', '2026-04-05T12:00:00+08:00')
        self.request('b', '2026-04-05T10:00:00+08:00')
        self.local.batch_items.return_value = [
            {'item_rank': 1, 'phase': 'delivered', 'download_complete': True, 'folders': {'source': {'files': 3}}},
            {'item_rank': 2, 'phase': 'resource_archived', 'download_complete': True, 'folders': {'source': {'files': 5}}},
        ]
        with patch('operator_status.request_status', return_value={'state': 'projects_delivered'}) as report:
            result = latest_batch(self.workspace, self.local)
        report.assert_called_once_with(self.workspace, current)
        self.assertEqual(result, {'href': '/?batch=' + current, 'submitted_at': '2026-04-05T12:00:00+08:00',
                                  'item_count': 2, 'state': 'projects_delivered', 'received_files': 8,
                                  'delivered_count': 1, 'resource_count': 1, 'paused': False})

    def test_batch_pause_comes_from_its_own_control_record(self):
        request = self.request('d', '2026-04-05T12:00:00+08:00')
        _, request_ref = read_record(self.workspace, REQUESTS, request)
        key = request + '-batch-continuation'
        publish_record(self.workspace, ACTIONS, key, {
            'record_type': 'batch_continuation_control', 'request_ref': request_ref,
            'state': 'paused', 'revision': 1, 'observed_at': '2026-04-05T13:00:00+08:00',
        })
        self.local.batch_items.return_value = [{'item_rank': 1}, {'item_rank': 2}]
        with patch('operator_status.request_status', return_value={'state': 'scope_pending'}):
            result = latest_batch(self.workspace, self.local)
        self.assertTrue(result['paused'])
        self.assertEqual(result['state'], 'scope_pending')

    def test_partial_or_changed_proof_does_not_show_completion_or_total(self):
        self.request('c', '2026-04-05T10:00:00+08:00')
        self.local.batch_items.return_value = [
            {'item_rank': 1, 'phase': 'delivered', 'download_complete': True, 'folders': {'source': {'files': 3}}},
            {'item_rank': 2, 'phase': 'reader_review', 'download_complete': False},
        ]
        with patch('operator_status.request_status', return_value={'state': 'projects_delivered'}):
            result = latest_batch(self.workspace, self.local)
        self.assertEqual(result['state'], 'needs_review')
        self.assertIsNone(result['received_files'])
        self.assertEqual(result['delivered_count'], 1)

    def test_no_request_is_not_a_waiting_download(self):
        self.assertIsNone(latest_batch(self.workspace, self.local))
        self.local.batch_items.assert_not_called()

    def test_fresh_review_progress_is_bounded_by_the_current_run_and_uses_no_catalog(self):
        updated = '2026-04-05T12:00:00+08:00'
        path = self.workspace / REVIEW_PROGRESS
        path.parent.mkdir(parents=True)
        stage = {'id': 'semantic', 'state': 'done', 'method': 'read_only', 'observed_at': updated,
                 'owner': '独立验收', 'result': '已核对原文', 'path': 'G:/private.json'}
        path.write_text(json.dumps({'schema_version': 1, 'run_id': REVIEW_RUN_ID, 'updated_at': updated,
                                    'title': '本次开发与验收', 'stages': [stage]}, ensure_ascii=False), encoding='utf-8')

        handler = object.__new__(Handler)
        handler.path = '/api/local-status?view=run'
        handler.headers = Message()
        handler.headers['Host'] = '127.0.0.1:8772'
        handler.server = SimpleNamespace(authority='127.0.0.1:8772', path_workspace=self.workspace, snapshot=Mock())
        handler.send = Mock()
        handler.route('GET')
        handler.server.snapshot.get.assert_not_called()
        status, response = handler.send.call_args.args
        self.assertEqual(status, 200)
        self.assertEqual(response['sync_state'], 'live')
        self.assertEqual(response['updated_at'], updated)
        self.assertEqual([row['id'] for row in response['stages']], [key for key, _ in REVIEW_STAGES])
        rows = {row['id']: row for row in response['stages']}
        self.assertEqual(rows['semantic']['result'], '已核对原文')
        self.assertNotIn('path', rows['semantic'])
        self.assertEqual(rows['dispatch']['state'], 'unknown')

    def test_missing_or_invalid_review_progress_never_displays_completion(self):
        path = self.workspace / REVIEW_PROGRESS
        self.assertEqual(review_progress(self.workspace), {'sync_state': 'unavailable'})
        path.parent.mkdir(parents=True)
        updated = '2026-04-05T12:00:00+08:00'
        stage = {'id': 'semantic', 'state': 'done', 'method': 'executed', 'observed_at': updated}
        record = {'schema_version': 1, 'run_id': REVIEW_RUN_ID, 'updated_at': updated,
                  'title': '本次开发与验收', 'stages': [stage]}
        cases = (
            '{',
            json.dumps({**record, 'run_id': 'another-run'}),
            json.dumps({**record, 'stages': [{**stage, 'method': 'unverified'}]}),
            json.dumps({**record, 'stages': [{**stage, 'result': 'https://private.example'}]}),
            json.dumps({**record, 'stages': [stage, stage]}),
            json.dumps({**record, 'stages': [{**stage, 'observed_at': '2026-04-05T12:00:01+08:00'}]}),
        )
        for raw in cases:
            with self.subTest(raw=raw):
                path.write_text(raw, encoding='utf-8')
                self.assertEqual(review_progress(self.workspace), {'sync_state': 'unavailable'})
