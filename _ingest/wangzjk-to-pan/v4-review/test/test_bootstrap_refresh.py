"""Check that a new readback cannot change the one frozen Native request."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import bootstrap_refresh as refresh


class BootstrapRefreshTest(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.clock = datetime.now(timezone.utc) - timedelta(seconds=1)
        self.intent_at = (self.clock - timedelta(seconds=15)).isoformat()
        self.stopped = self.clock - timedelta(hours=1)
        self.request = 'transfer-' + '8' * 40
        self.task_id = 'transfer-' + 'b' * 40
        self.session = 'session-11111111-1111-4111-8111-111111111111'
        self.thread = '11111111-1111-4111-8111-111111111111'
        self.browser = {'browserSession': 'browser', 'panTab': 'share', 'accountTab': 'account'}
        self.inputs = {'acquisition_scope': 'project_folder', 'item_rank': 1,
                       'transfer_request_ref': {'path': refresh.REQUESTS + self.request + '.json', 'sha256': '1' * 64},
                       'current_account_ref': {'path': refresh.DECISIONS + self.request + '-current-account.json', 'sha256': '2' * 64},
                       'capacity_policy_ref': {'path': refresh.DECISIONS + self.request + '-elastic-capacity.json', 'sha256': '3' * 64}}
        self.original_order = refresh.publish_record(self.root, refresh.DECISIONS, self.request + '-user-work-order', {
            'confirmed_at': (self.stopped - timedelta(hours=1)).isoformat(), 'user_thread_id': self.thread,
            'user_turn_id': self.thread, 'user_message_id': self.thread})
        self.account_selection = {'previous_official_receipt_ref': {'path': 'original', 'sha256': '4' * 64},
                                  'evidence_class': 'official-account-fixture', 'same_registered_session': True,
                                  'same_selected_browser_and_account_tab': True, 'official_personal_drive_logged_in': True}
        self.scope = refresh.publish_record(self.root, refresh.RECEIPTS, self.request + '-scope', {
            'result': {'dedicated_transfer_readback': {'account_selection_readback': self.account_selection}}})
        self.task = {'target_session_id': self.session, 'inputs': {'scope_receipt_ref': self.scope}}
        self.task_ref = refresh.publish_record(self.root, refresh.TASKS, self.task_id, self.task)
        self.refs = {'task_ref': self.task_ref, 'stop_ref': {'path': refresh.RECEIPTS + self.task_id + '.json', 'sha256': '5' * 64},
                     'batch_order_ref': self.original_order}
        self.manifest = {**dict(zip(refresh.VERSION_FIELDS, ('wangzjk.com', '606044', 'article-v1', 'resource-v1'))),
                         'source_id': 'source-v1', 'source_revision': 'rev1', 'share_sha256': '6' * 64,
                         'destination': '/apps/example', 'roots': [{'source_id': 'parent-v1', 'name': 'fixture parent', 'is_dir': True}],
                         'files': [], 'scope': 'selected_roots_only', 'acquisition_scope': 'project_folder', 'root_count': 1,
                         'capacity_policy_ref': self.inputs['capacity_policy_ref'], 'size_evidence': {'kind': 'unknown', 'observed_at': self.stopped.isoformat()}}
        original = patch.object(refresh, 'original_binding', return_value=(self.request, self.inputs, self.browser,
                                self.manifest, self.refs, self.stopped))
        original.start()
        self.addCleanup(original.stop)
        self.latest_manifest = deepcopy(self.manifest)
        self.latest_manifest['size_evidence']['observed_at'] = self.clock.isoformat()

    def prepare(self):
        with patch.object(refresh, 'now', return_value=self.intent_at), patch.object(refresh, 'no_prior_effect'):
            return refresh.prepare_bootstrap_refresh(self.root, self.task_id)

    def register_order(self, **changes):
        self.user_fields = {'confirmed_at': (self.clock - timedelta(minutes=2)).isoformat(), 'user_thread_id': self.thread,
                            'user_turn_id': '22222222-2222-4222-8222-222222222222',
                            'user_message_id': '33333333-3333-4333-8333-333333333333', **changes}
        with patch.object(refresh, 'now', return_value=self.clock.isoformat()):
            return refresh.register_bootstrap_user_order(self.root, self.task_id, **self.user_fields)

    def write_readback(self, result, manifest=None):
        task_id = result['task_id']
        new_ref = refresh.publish_record(self.root, refresh.RANGES, 'frozen-fresh-mother', manifest or self.latest_manifest)
        time = self.clock.isoformat()
        dispatch = {'taskId': task_id, 'sha256': result['task_ref']['sha256'], 'sessionId': self.session,
                    'kind': 'dedicated_transfer_readback', 'at': (self.clock - timedelta(seconds=2)).isoformat()}
        (self.root / refresh.DISPATCHES).mkdir(parents=True, exist_ok=True)
        for suffix, attempt in (('attempt', dispatch), ('accepted', {**dispatch, 'accepted': True})):
            (self.root / refresh.DISPATCHES / (task_id + '.' + suffix + '.json')).write_text(json.dumps(attempt), encoding='utf-8')
        item = {**{key: self.latest_manifest[key] for key in refresh.VERSION_FIELDS}, 'canonical_share_sha256': self.manifest['share_sha256'],
                'browser_tab_id': self.browser['panTab'], 'item_rank': 1, 'source_root_id': 'parent-v1', 'root_count': 1,
                'size_evidence': self.latest_manifest['size_evidence'], 'project_folder_visible': True,
                **dict.fromkeys(('security_verification_visible', 'login_required', 'site_rejection_visible'), False)}
        self.proof = {**self.inputs, 'observed_at': time, 'cloud_submissions': 0, 'browser_binding': self.browser,
                      'target': self.manifest['destination'], 'evidence_class': 'normal_dsh_browser_readback',
                      'account_selection_readback': deepcopy(self.account_selection),
                      'item_results': [item], 'range_manifests': [new_ref],
                      **dict.fromkeys(('account_matches', 'account_logged_in', 'target_readback_verified', 'original_share_tab_restored'), True),
                      **dict.fromkeys(('current_official_challenge_visible', 'cloud_children_accessed',
                                      'cloud_subdirectories_entered_or_listed', 'legacy_queue_changed'), False),
                      'target_occupancy': {'direct_layer_only': True, 'complete': True, 'terminal_proven': True, 'same_name_occupancy': 0},
                      'capacity': {'observed_at': time, 'allow': True, 'account_matches': True, 'capacity_region_confirmed': True,
                                   'evidence_class': 'normal_ui_dom', 'source_url': 'https://pan.baidu.com/disk/main',
                                   'minimum_free_bytes': 100_000_000_000, 'remaining_bytes': 17}}
        self.receipt = {'schema_version': 1, 'plan_version': 'V4', 'state': 'needs_followup', 'producer': 'dsh',
                        'record_type': 'dsh_receipt', 'task_id': task_id, 'task_sha256': result['task_ref']['sha256'],
                        'session_id': self.session, 'execution_allowed': False, 'cwd': str(self.root),
                        'result': {'dedicated_transfer_readback': self.proof}}
        self.receipt_ref = refresh.publish_record(self.root, refresh.RECEIPTS, task_id, self.receipt)

    def validate(self, clock=None):
        return refresh.bootstrap_refresh_time(self.root, self.task_id, self.task_ref, self.task, self.scope, clock or self.clock)

    def test_prepare_is_append_only_and_fresh_confirmation_required(self):
        result = self.prepare()
        self.assertEqual(self.prepare(), result)
        formed = refresh.pinned(self.root, refresh.TASKS, result['task_ref'])
        self.assertEqual(formed['inputs'], self.inputs)
        self.assertIs(formed['execution_allowed'], False)
        self.assertFalse((self.root / '_exchange/control/transfer-actions').exists())
        self.assertIsNone(self.validate())
        self.write_readback(result)
        with self.assertRaisesRegex(ValueError, '用户确认'):
            self.validate()
        self.assertEqual(self.register_order(), self.register_order())
        self.assertEqual(self.validate(), self.clock)
        refresh.publish_record(self.root, refresh.PLANS, self.task_id, {'plan': 'published after fresh admission'})
        self.assertEqual(self.validate(), self.clock)
        with self.assertRaisesRegex(ValueError, '过期'):
            self.validate(self.clock + timedelta(seconds=refresh.CURRENT_ACCOUNT_SCOPE_MAX_SECONDS + 1))

    def test_different_account_size_version_scope_and_collision_are_refused(self):
        result = self.prepare()
        self.register_order()
        self.write_readback(result)
        for field, value in (
            ('browser_binding', {**self.browser, 'accountTab': 'elsewhere'}),
            ('transfer_request_ref', {**self.inputs['transfer_request_ref'], 'sha256': 'e' * 64}),
            ('account_selection_readback', {**self.account_selection, 'same_registered_session': False}),
            ('item_results', [{**self.proof['item_results'][0], 'resource_version_id': 'next'}]),
            ('item_results', [{**self.proof['item_results'][0], 'size_evidence': self.manifest['size_evidence']}]),
            ('target_occupancy', {**self.proof['target_occupancy'], 'same_name_occupancy': 1}),
        ):
            with self.subTest(field=field, value=value):
                changed = {**self.receipt, 'result': {'dedicated_transfer_readback': {**self.proof, field: value}}}
                (self.root / self.receipt_ref['path']).write_bytes(refresh.payload(changed))
                with self.assertRaises(ValueError):
                    self.validate()

    def test_existing_claim_marker_or_operation_rejects_prepare(self):
        conflict = {'binding': {'task_ref': self.task_ref}}
        path = refresh.publish_record(self.root, refresh.CLAIMS, 'quick-v4-claim-scope-example', conflict)
        with self.assertRaisesRegex(ValueError, '申领记录'):
            refresh.no_prior_effect(self.root, self.task_id, self.manifest)
        (self.root / path['path']).unlink()
        journal = Mock()
        journal.path.is_file.return_value = True
        journal.lock_path.exists.return_value = False
        journal.operations.return_value = [{'article_ids': ['606044'], 'share_url': 'fixture'}]
        with patch.object(refresh, 'run_path', return_value={'Journal': Mock(return_value=journal)}):
            with self.assertRaisesRegex(ValueError, '台账操作'):
                refresh.no_prior_effect(self.root, self.task_id, self.manifest)
        refresh.publish_record(self.root, refresh.PLANS, self.task_id, {'plan': 'fixture'})
        with self.assertRaisesRegex(ValueError, '已有计划'):
            refresh.no_prior_effect(self.root, self.task_id, self.manifest)


if __name__ == '__main__':
    unittest.main()
