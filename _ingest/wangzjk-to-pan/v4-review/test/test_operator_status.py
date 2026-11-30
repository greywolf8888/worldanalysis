from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from operator_status import latest_batch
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
