from contextlib import ExitStack, nullcontext
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from test_cutover import ROOT, sender
import test_cutover
import transfer_requests
from lib import crawl, journal

sys.path.insert(0, str(ROOT / '_tools'))
import dsh_download_authorize as producer
import dsh_download_receipt as receipts
from dsh_download_receipt import CLAIMS, CONFIRMATIONS, verify_download_receipt


class DownloadAuthorizeTest(unittest.TestCase):
    def setUp(self):
        fixture = test_cutover.CutoverBatch()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture = fixture
        self.root = fixture.root
        self.output = 'intake/02_样本/储存/独立来件'
        self.session = 'session-00000000-0000-4000-8000-000000000123'
        self.tabs = {'browserSession': 'browser:fixture', 'siteTab': 'site', 'panTab': 'share', 'accountTab': 'account'}
        task_ref = fixture.fixture()
        task, _ = sender.pin(task_ref, sender.TASKS, root=self.root)
        selection, _ = sender.pin(task['inputs']['frozen_selection_ref'], sender.DECISIONS, root=self.root)
        item = selection['items'][0]
        manifest, _ = sender.pin(item['range_manifest_ref'], sender.RANGES, root=self.root)
        share = 'https://pan.baidu.com/s/1WorldanalysisDownloadExample1'
        manifest['share_sha256'] = sha256(share.encode()).hexdigest()
        item['range_manifest_ref'] = fixture.store(item['range_manifest_ref']['path'], manifest)
        selection['selection_sha256'] = sender.selection_sha256(selection['items'])
        selection['ordered_items_sha256'] = sender.ordered_items_sha256(selection['items'])
        frozen = fixture.store(task['inputs']['frozen_selection_ref']['path'], selection)
        decision, _ = sender.pin(task['authorization_ref'], sender.DECISIONS, root=self.root)
        for key in ('selection_sha256', 'ordered_items_sha256'):
            decision[key] = selection[key]
        decision['frozen_selection_ref'] = frozen
        task['authorization_ref'] = fixture.store(task['authorization_ref']['path'], decision)
        task['inputs'] = {'frozen_selection_ref': frozen, 'intake_binding': {'version_id': 'fixture', 'root': 'intake'}}
        task['target_session_id'] = self.session
        self.transfer_ref = fixture.store(task_ref['path'], task)
        registration = fixture.store(sender.DEDICATED_BINDING, {'purpose': 'read_only_preflight',
                                     'project_path': self.root.as_posix(), 'session_id': self.session})
        self.account = fixture.store(sender.RECEIPTS + 'fixture-account.json', {
            'session_id': self.session, 'producer': 'dsh', 'execution_allowed': False})
        self.runner = fixture.store(sender.RECEIPTS + 'fixture-runner.json', {'test_fixture': True})
        self.route = {'schema_version': 1, 'mode': 'dedicated', 'revision': 1, 'task_ref': self.transfer_ref,
                      'session_id': self.session, 'desktop_binding_ref': registration, 'readback_ref': self.account,
                      'browser_binding': self.tabs, 'intake_binding': task['inputs']['intake_binding']}
        fixture.store(sender.EXECUTOR_ROUTE, self.route)
        plan, approval, plan_ref, scopes = sender.build_artifacts(self.transfer_ref, root=self.root, clock=fixture.clock)
        fixture.store(plan_ref['path'], plan)
        fixture.store(plan['authorization_ref']['path'], approval)
        self.plan_ref = plan_ref
        cloud = scopes[0]['destination']
        store = (self.root / self.output).parent
        store.mkdir(parents=True)
        branch = self.root / '_ingest/wangzjk-to-pan'
        state = branch / 'state'
        self.patches = ExitStack()
        self.addCleanup(self.patches.close)
        self.patches.enter_context(patch.multiple(producer.dsh, PROJECT=self.root, DISPATCH_LOCK=self.root / 'dispatch.lock'))
        self.patches.enter_context(patch.object(sender, 'BRANCH', branch))
        self.patches.enter_context(patch.object(journal, 'BRANCH_ROOT', self.root))
        self.patches.enter_context(patch.object(crawl, 'BRANCH_ROOT', self.root))
        self.ready = self.patches.enter_context(patch.object(producer.dsh, 'download_stage_gate',
                                               return_value='awaiting_verified_runner'))
        self.patches.enter_context(patch.object(producer.dsh, 'read_desktop_binding', return_value={'session_id': self.session}))
        self.patches.enter_context(patch.object(producer.dsh, 'intake_binding', return_value={'root': str(self.root / 'intake')}))
        self.patches.enter_context(patch('workspace_paths.read_bindings', return_value=('observed', [
            {'category': '02_样本', 'state': 'observed', 'source': str(store)}])))
        self.account_check = self.patches.enter_context(patch.object(producer.dsh, 'verified_readback',
                                    return_value=(self.account, {'browser_binding': self.tabs})))
        self.runner_check = self.patches.enter_context(patch.object(producer.dsh, 'verify_download_runner', return_value=self.runner))
        self.journal = journal.Journal(state)
        sender.CrawlQueue(state).set_phase('paused', 'isolated fixture')
        target = fixture.store('fixture-journal-target.json', {'kind': 'target_confirmation', 'path': cloud, 'confirmed': True})
        self.journal.set_target(cloud, target['path'])
        operation = self.journal.prepare(item['article_id'], share, cloud, manifest['roots'], 'isolated', 'account-fixture')
        self.operation = operation['operation_id']
        self.journal.claim(self.operation)
        success = fixture.store('fixture-journal-success.json', {'kind': 'transfer_receipt', 'operation_id': self.operation,
                                'destination': cloud, 'account_ref': 'account-fixture', 'success': True,
                                'source_ids': [row['source_id'] for row in manifest['roots']]})
        self.journal.receipt(self.operation, success['path'])
        roots = [{**manifest['roots'][0], 'target_id': 'target-fixture'}]
        readback = fixture.store('fixture-journal-readback.json', {'kind': 'root_readback', 'operation_id': self.operation,
                                 'destination': cloud, 'account_matches': True, 'rows': roots})
        self.journal.verify(self.operation, readback['path'], roots, cloud, True)
        fixture.store(CLAIMS + 'quick-v4-claim-scope-00000000000000000000000000000001.json', {
            'kind': 'immutable_order_and_scope_preclaim', 'operation_id': self.operation, 'binding': {
                'task_ref': self.transfer_ref, 'plan_ref': plan_ref, 'item_rank': 1,
                'queue_item_id': item['queue_item_id'], 'range_manifest_ref': item['range_manifest_ref']}})

    def authorize(self, consent, rank=1, *, direct_user_ref=None):
        return producer.authorize('fixture-task', rank, self.operation, self.output, 'fixture-runner', None, sender,
                                  consent, direct_user_ref=direct_user_ref)

    def test_catalog_journal_scope_validates_once_and_discards_changed_bytes(self):
        expected = self.journal.get(self.operation)
        with patch.object(self.journal, '_load_with_bytes', wraps=self.journal._load_with_bytes) as load:
            with self.journal.catalog_read_operations() as catalog_journal:
                catalog_journal.get(self.operation)['state'] = 'prepared'
                self.assertEqual(catalog_journal.get(self.operation), expected)
            self.assertEqual(load.call_count, 1)
        with self.assertRaisesRegex(journal.JournalError, 'scope has closed'):
            catalog_journal.get(self.operation)

        stamp = self.journal._catalog_file_stamp()
        with patch.object(self.journal, '_catalog_file_stamp', return_value=stamp):
            with self.assertRaisesRegex(journal.JournalError, 'changed during catalog verification'):
                with self.journal.catalog_read_operations() as current:
                    self.assertEqual(current.get(self.operation), expected)
                    raw = self.journal.path.read_bytes()
                    self.journal.path.write_bytes(raw[:-1] + b' ')

    def test_affirmative_exact_scope_is_accepted_by_existing_download_verifier(self):
        operator = Mock(return_value=True)
        issued = self.authorize(operator)
        self.assertEqual(self.runner_check.call_count, 2)
        lines, _ = operator.call_args.args
        self.assertIn('目录/课程.txt  ·  17 字节', lines)
        self.assertIn(f'正式收件 {self.root / self.output}', lines)
        self.assertEqual(operator.call_args.kwargs['confirm_label'], '确认本次下载')
        received = verify_download_receipt(self.root, authorization_ref=issued['authorization_ref'],
                      transfer_task_ref=self.transfer_ref, expected_session=self.session, journal=self.journal)
        self.assertEqual(received['source_folder'], self.output)
        self.assertFalse(received['download_complete'])
        original = (self.root / issued['authorization_ref']['path']).read_bytes()
        with self.assertRaisesRegex(ValueError, '已有下载授权'):
            self.authorize(operator)
        self.assertEqual((self.root / issued['authorization_ref']['path']).read_bytes(), original)

    def test_hold_wrong_scope_and_default_decline_write_nothing(self):
        operator = Mock(return_value=False)
        self.ready.return_value = 'platform_hold'
        with self.assertRaisesRegex(ValueError, '平台仍暂停'):
            self.authorize(operator)
        self.ready.return_value = 'awaiting_verified_runner'
        with self.assertRaisesRegex(ValueError, '顺位唯一'):
            self.authorize(operator, rank=2)
        operator.assert_not_called()
        self.assertIsNone(self.authorize(operator))
        self.assertFalse((self.root / CONFIRMATIONS).exists())

    def test_changed_evidence_after_opening_window_aborts(self):
        def confirm(*args, **kwargs):
            self.account_check.return_value = (self.account, {'browser_binding': {**self.tabs, 'accountTab': 'elsewhere'}})
            return True

        with self.assertRaisesRegex(ValueError, '与该项转存会话不同'):
            self.authorize(confirm)
        self.assertFalse((self.root / CONFIRMATIONS).exists())

    def test_saved_native_transfer_remains_attributable_after_route_rollback(self):
        task, _ = sender.pin(self.transfer_ref, sender.TASKS, root=self.root)
        attempt_path = transfer_requests.DISPATCHES + 'fixture-task.native-corrective-attempt.json'
        receipt_path = sender.RECEIPTS + 'fixture-task-native-corrective-run.json'
        self.fixture.store(attempt_path, {'taskId': 'fixture-task', 'taskRef': self.transfer_ref,
                                        'sessionId': self.session, 'planRef': self.plan_ref})
        result = {'state': 'transferred', 'cloud_submissions': 1, 'unresolved': [], 'plan_ref': self.plan_ref,
                  'verified': [{'state': 'saved_root_verified', 'operation_id': self.operation, 'target_ids': ['target-fixture']}]}
        envelope = {'record_type': 'dsh_receipt', 'producer': 'dsh', 'task_id': 'fixture-task',
                    'task_sha256': self.transfer_ref['sha256'], 'session_id': self.session,
                    'result': {'confirmed_transfer': result}}
        self.fixture.store(receipt_path, envelope)
        paused = {'schema_version': 1, 'mode': 'paused', 'revision': 2}
        self.fixture.store(sender.EXECUTOR_ROUTE, paused)
        with patch.object(producer.dsh, 'transfer_policy', return_value=sender):
            self.assertEqual(transfer_requests.native_transfer_state(self.root, 'fixture-task', self.transfer_ref, task),
                             'execution_response_received')
            with self.assertRaisesRegex(ValueError, '当前专用执行归属'):
                producer.reviewed_transfer('fixture-task', 1, self.operation, sender)
            self.assertEqual(sender.execution_route(self.root), paused)
            result['verified'][0]['target_ids'] = ['other-target']
            self.fixture.store(receipt_path, envelope)
            self.assertEqual(transfer_requests.native_transfer_state(self.root, 'fixture-task', self.transfer_ref, task),
                             'execution_reconcile_required')
        self.assertFalse((self.root / CONFIRMATIONS).exists())

    def test_grouped_download_route_reuses_only_historical_transfer_binding(self):
        dsh = producer.dsh
        parent = 'transfer-' + 'a' * 40
        child = transfer_requests.ranked_task_id(parent, 1)
        group_ref = {'path': '_exchange/control/acquisition-groups/fixture.json', 'sha256': '1' * 64}
        request = {'record_id': parent, 'items': [{'item_rank': 1}], 'transport_first': True}
        request_ref = self.fixture.store(transfer_requests.REQUESTS + parent + '.json', request)
        registration = self.fixture.store(sender.DEDICATED_BINDING, {'purpose': 'read_only_preflight',
            'project_path': self.root.as_posix(), 'session_id': self.session, 'schema_version': 1})
        scope_proof = {'account_matches': True, 'target_readback_verified': True, 'acquisition_scope': 'project_folder',
                       'transfer_request_ref': request_ref, 'item_results': [{'item_rank': 1}], 'browser_binding': self.tabs,
                       'observed_at': (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()}
        scope_ref = self.fixture.store(sender.RECEIPTS + 'historical-readback.json', {'producer': 'dsh',
             'execution_allowed': False, 'session_id': self.session, 'result': {'dedicated_transfer_readback': scope_proof}})
        task = {'task_id': child, 'target_session_id': self.session,
                'inputs': {'acquisition_scope': 'project_folder', 'request_item_rank': 1,
                           'intake_binding': self.route['intake_binding'], 'scope_receipt_ref': scope_ref,
                           'kind': 'confirmed_transfer', 'transfer_request_ref': request_ref}}
        task_ref = self.fixture.store(sender.TASKS + child + '.json', task)
        pause = {'mode': 'paused', 'schema_version': 1, 'revision': 2}
        self.fixture.store(sender.EXECUTOR_ROUTE, pause)
        saved = {'transfer_task_ref': task_ref, 'task': task, 'request_ref': request_ref,
                 'operation_id': self.operation, 'item': {'article_id': '900001'},
                 'scope': {'source_sha256': 'a' * 64}, 'auth': {'acquisition_scope': 'project_folder'},
                 'targets': {'saved-folder': 'saved-id'}}
        policy = SimpleNamespace(BRANCH=sender.BRANCH, CrawlQueue=sender.CrawlQueue, EXECUTOR_ROUTE=sender.EXECUTOR_ROUTE,
            DEDICATED_BINDING=sender.DEDICATED_BINDING, RECEIPTS=sender.RECEIPTS, TASKS=sender.TASKS,
            GROUP_DOWNLOAD_PURPOSE=sender.GROUP_DOWNLOAD_PURPOSE, pin=sender.pin,
            dedicated_execution_binding=sender.dedicated_execution_binding, execution_target=sender.execution_target,
            execution_route=lambda *_: sender.execution_route(self.root))
        with patch.multiple(dsh, DESKTOP_READBACK_BINDING=self.root / registration['path'],
                            transfer_policy=Mock(return_value=policy),
                            desktop_preflight=Mock(return_value={'session': {'read_only_ready': True}}),
                            settled_native_saved_download=Mock(return_value=saved)), \
                patch('grouped_acquisition.assert_group_download_ready', side_effect=ValueError('组内还缺正式转存')):
            with self.assertRaisesRegex(ValueError, '组内还缺'):
                dsh.enable_group_download(parent, child)
            self.assertEqual(policy.execution_route(), pause)
        with patch.multiple(dsh, DESKTOP_READBACK_BINDING=self.root / registration['path'],
                            transfer_policy=Mock(return_value=policy),
                            desktop_preflight=Mock(return_value={'session': {'read_only_ready': True}}),
                            settled_native_saved_download=Mock(return_value=saved)), \
                patch('grouped_acquisition.assert_group_download_ready', return_value={'group_ref': group_ref}):
            route = dsh.enable_group_download(parent, child)
            self.assertEqual(route['revision'], 3)
            self.assertEqual(route['purpose'], sender.GROUP_DOWNLOAD_PURPOSE)
            self.assertEqual(route['readback_ref'], scope_ref)
            with self.assertRaisesRegex(ValueError, 'DEDICATED_ROUTE_IS_DOWNLOAD_ONLY'):
                sender.execution_target(task_ref, self.root)
            self.assertEqual(producer.reviewed_transfer(child, 1, self.operation, policy, settled=saved)[3]['session_id'],
                             self.session)
            with self.assertRaisesRegex(ValueError, '冻结申请'):
                dsh.grouped_download_binding(policy, task_ref, task, {**route, 'group_ref': {'sha256': '2' * 64}})
            with self.assertRaisesRegex(ValueError, '原专用操作'):
                dsh.enable_group_download(parent, child)
            self.fixture.store(sender.EXECUTOR_ROUTE, {**pause, 'revision': 4})
            download_id = 'download-' + sha256(f'{child}:1:{self.operation}'.encode()).hexdigest()[:40]
            self.fixture.store(CONFIRMATIONS + download_id + '.json', {'fixture_unresolved': True})
            with self.assertRaisesRegex(ValueError, '已有下载授权或原尝试'):
                dsh.enable_group_download(parent, child)
            self.assertEqual(policy.execution_route()['revision'], 4)

    def test_direct_user_download_can_renew_without_changing_original_message_or_output(self):
        confirmed = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        task_id = 'download-' + sha256(f'fixture-task:1:{self.operation}'.encode()).hexdigest()[:40]
        task, _ = sender.pin(self.transfer_ref, sender.TASKS, root=self.root)
        task['inputs'].update(kind='confirmed_transfer', acquisition_scope='project_folder', request_item_rank=1,
                              transfer_request_ref={'path': '_exchange/control/requests/fixture.json', 'sha256': 'a' * 64},
                              current_account_ref=self.account)
        self.transfer_ref = self.fixture.store(self.transfer_ref['path'], task)
        auth = {'acquisition_scope': 'project_folder', 'download_provider': producer.WINDOWS_CLIENT,
                'session_id': self.session, 'browser_session': self.tabs['browserSession'],
                'transfer_task_ref': self.transfer_ref, 'operation_id': self.operation, 'item_rank': 1,
                'output_folder': self.output, 'intake_binding': task['inputs']['intake_binding'],
                'client_account_ref': self.account}
        item = {'range_manifest_ref': {'path': 'range.json'}, 'queue_item_id': 'sample', 'source_revision': 'rev'}
        targets = {'独立来件': 'target-root'}
        review = {'authorization': auth, 'target_roots': targets, 'route_revision': 1,
                  'range_manifest_ref': item['range_manifest_ref']}
        intent = {'schema_version': 1, 'record_type': 'user_direct_g_drive_download', 'producer': 'codex-control',
                  'record_id': task_id + '-direct-user', 'state': 'confirmed', 'confirmation_actor': 'user',
                  'confirmation_channel': receipts.DIRECT_CHANNEL, 'execution_allowed': False,
                  'operation': receipts.DOWNLOAD_OPERATION, 'transfer_task_ref': self.transfer_ref,
                  'transfer_request_ref': task['inputs']['transfer_request_ref'], 'item_rank': 1, 'request_item_rank': 1,
                  'operation_id': self.operation, 'output_folder': self.output, 'confirmed_at': confirmed,
                  'user_message_reference': 'codex-turn:00000000-0000-4000-8000-000000000123'}
        legacy_path = sender.DECISIONS + intent['record_id'] + '.json'
        prompt = Mock(side_effect=AssertionError('direct user confirmation does not prompt again'))
        legacy = self.fixture.store(legacy_path, intent)
        self.assertEqual(receipts.direct_download_instruction(vars(sender), self.root, legacy, task_id, auth,
                                                              task, targets), intent)
        with patch.object(producer, 'inspect', return_value=review) as inspect:
            wrong = self.fixture.store(legacy_path, {**intent, 'output_folder': 'other-source'})
            with self.assertRaisesRegex(ValueError, '流水、顺位或收件路径不一致'):
                self.authorize(prompt, direct_user_ref=wrong)
            expired = self.fixture.store(legacy_path, {**intent, 'confirmed_at': '2020-01-01T00:00:00+00:00',
                                         'user_message_reference': 'codex-turn:00000000-0000-4000-8000-000000000122'})
            original_bytes = (self.root / legacy_path).read_bytes()
            with self.assertRaisesRegex(ValueError, '授权已过期'):
                self.authorize(prompt, direct_user_ref=expired)
            wrong_id = intent['record_id'] + '-' + '0' * 24
            wrong = self.fixture.store(sender.DECISIONS + wrong_id + '.json', {**intent, 'record_id': wrong_id})
            with self.assertRaisesRegex(ValueError, '续授权记录编号'):
                self.authorize(prompt, direct_user_ref=wrong)
            self.assertFalse((self.root / CONFIRMATIONS).exists())
            successor_id = receipts.direct_download_successor_id(task_id, intent['user_message_reference'], confirmed)
            intent = {**intent, 'record_id': successor_id}
            path = sender.DECISIONS + successor_id + '.json'
            direct = self.fixture.store(path, intent)
            result = self.authorize(prompt, direct_user_ref=direct)
            self.assertEqual(inspect.call_count, 8)
        self.assertEqual((self.root / legacy_path).read_bytes(), original_bytes)
        prompt.assert_not_called()
        ref = result['authorization_ref']
        saved, _ = sender.pin(ref, CONFIRMATIONS, root=self.root)
        self.assertEqual(saved['direct_user_instruction_ref'], direct)
        self.assertEqual(saved['user_message_reference'], intent['user_message_reference'])
        self.assertEqual(saved['confirmed_at'], confirmed)
        self.assertGreater(receipts.download_binding_time(saved), receipts.checked_time(confirmed))
        scope = {'destination': '/actual', 'bytes': 321}
        args = dict(transfer_task_ref=self.transfer_ref, expected_session=self.session, journal=self.journal)
        with patch.object(receipts, 'verified_transfer', return_value=(task, item, scope, targets)), \
                patch.object(receipts, 'valid_client', return_value=True):
            verified = verify_download_receipt(self.root, authorization_ref=ref, **args)
            self.assertEqual(verified['state'], 'awaiting_evidence')
            self.assertEqual(verified['source_folder'], self.output)
            self.fixture.store(path, {**intent, 'request_item_rank': 2})
            with self.assertRaisesRegex(ValueError, 'REFERENCE_BYTES_CHANGED'):
                verify_download_receipt(self.root, authorization_ref=ref, **args)

    def test_project_folder_never_opens_the_legacy_file_confirmation(self):
        task, _ = sender.pin(self.transfer_ref, sender.TASKS, root=self.root)
        self.fixture.store(self.transfer_ref['path'], {**task, 'inputs': {**task['inputs'], 'acquisition_scope': 'project_folder'}})
        operator = Mock(return_value=True)
        with self.assertRaisesRegex(ValueError, '当前专用执行归属未绑定'):
            self.authorize(operator)
        operator.assert_not_called()
        self.assertFalse((self.root / CONFIRMATIONS).exists())

    def test_automatic_download_binds_only_the_current_saved_rank_and_original_batch_order(self):
        parent = 'transfer-' + '8' * 40
        rank = 2
        version = 'rv_' + 'a' * 64
        binding = {'layout': producer.UNIFIED_INTAKE_LAYOUT, 'root': '统一来件', 'version_id': 'fixture'}
        (self.root / binding['root']).mkdir()
        child = transfer_requests.ranked_task_id(parent, rank)
        confirmed = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        observed = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        request = {'record_id': parent, 'observed_at': observed, 'transport_first': True,
                   'items': [{'item_rank': 1}, {'item_rank': rank}]}
        request_ref = self.fixture.store(transfer_requests.REQUESTS + parent + '.json', request)
        order_id = parent + '-user-work-order'
        order = {'schema_version': 1, 'record_type': 'user_batch_acquisition_order', 'producer': 'codex-control',
                 'record_id': order_id, 'request_ref': request_ref, 'execution_allowed': False,
                 'confirmed_at': confirmed, 'operations': ['transfer_project_folder', 'download_project_folder'],
                 'confirmation_actor': 'user', 'confirmation_channel': 'codex_direct_user_work_order',
                 'user_thread_id': '00000000-0000-4000-8000-000000000123',
                 'user_turn_id': '00000000-0000-4000-8000-000000000124',
                 'user_message_id': '00000000-0000-4000-8000-000000000125'}
        order_ref = self.fixture.store(sender.DECISIONS + order_id + '.json', order)
        inputs = {'kind': 'confirmed_transfer', 'acquisition_scope': 'project_folder', 'intake_binding': binding,
                  'request_item_rank': rank, 'transfer_request_ref': request_ref, 'batch_order_ref': order_ref}
        child_ref = self.fixture.store(sender.TASKS + child + '.json', {'inputs': inputs})
        mother = '实际母目录'
        output = producer.unified_folder_path(self.root, binding, version, mother).relative_to(self.root).as_posix()
        scope = {'transfer_task_ref': child_ref, 'root_name': mother,
                 'local_intake': {'download_parent': Path(output).parent.as_posix()}}
        runner_id = 'fixture-runner'
        download_id = 'download-' + sha256(f'{child}:1:{self.operation}'.encode()).hexdigest()[:40]
        identity = {'task_id': runner_id, 'operation_id': self.operation, 'download_task_id': download_id}
        context = (sender, self.route, {'resource_version_id': version}, {}, scope, identity)
        auth = {'download_provider': producer.WINDOWS_CLIENT, 'acquisition_scope': 'project_folder',
                'transfer_task_ref': child_ref, 'item_rank': 1, 'operation_id': self.operation,
                'output_folder': output, 'runner_receipt_ref': self.runner, 'download_readback_scope': scope}
        review = {'authorization': auth, 'target_roots': {mother: 'target'}, 'route_revision': 1,
                  'range_manifest_ref': {'path': 'scenario-range.json'}}
        report = {'state': 'execution_response_received', 'active_item_rank': rank, 'active_task_id': child}
        with patch.object(producer.dsh, 'install_v4_import_path'), \
                patch.object(transfer_requests, 'local_desktop_job', return_value=nullcontext()), \
                patch.object(transfer_requests, 'request_status', return_value=report), \
                patch.object(producer.dsh, '_native_saved_download_context', return_value=context), \
                patch.object(producer, 'settled_batch_download_runner', return_value=(runner_id, self.runner)), \
                patch.object(producer, 'inspect', side_effect=ValueError('待当前客户端下载能力核对')):
            with self.assertRaisesRegex(ValueError, '待当前客户端'):
                producer.authorize_current_batch_download(parent)
        self.assertFalse(list((self.root / sender.DECISIONS).glob('download-*')))
        with patch.object(producer.dsh, 'install_v4_import_path'), \
                patch.object(transfer_requests, 'local_desktop_job', return_value=nullcontext()), \
                patch.object(transfer_requests, 'request_status', return_value=report), \
                patch.object(producer.dsh, '_native_saved_download_context', return_value=context), \
                patch.object(producer, 'settled_batch_download_runner', return_value=(runner_id, self.runner)), \
                patch.object(producer, 'inspect', return_value=review) as inspect, \
                patch.object(producer, 'verify_download_receipt') as recovered:
            created = producer.authorize_current_batch_download(parent)
            repeated = producer.authorize_current_batch_download(parent)
        self.assertEqual(created['state'], 'authorized')
        self.assertEqual(repeated, {**created, 'state': 'authorization_present'})
        recovered.assert_called_once_with(self.root, authorization_ref=created['authorization_ref'],
                                          transfer_task_ref=child_ref, expected_session=self.session)
        self.assertEqual(inspect.call_args.args[:4], (child, 1, self.operation, str(self.root / output)))
        stored, _ = sender.pin(created['authorization_ref'], CONFIRMATIONS, root=self.root)
        intent, _ = sender.pin(stored['direct_user_instruction_ref'], sender.DECISIONS, root=self.root)
        self.assertEqual((intent['confirmed_at'], intent['request_item_rank'], intent['batch_order_ref']),
                         (confirmed, rank, order_ref))
        self.assertEqual(len(list((self.root / sender.DECISIONS).glob('download-*'))), 1)

    def test_current_batch_download_dispatch_waits_for_readback_and_never_replays_attempt(self):
        task_id = 'download-' + '4' * 40
        identity = {'download_task_id': task_id}
        context = (sender, self.route, {}, {}, {}, identity)
        current = ('execution_response_received', {'paused': False}, {}, context, self.transfer_ref, {})
        digest = '5' * 64
        on_hold = self.root / f'{task_id}.attempt.json'

        def notify(name, inputs):
            self.assertEqual((name, inputs), ('dsh_send_dedicated_download', {'taskId': task_id}))
            on_hold.write_text('{}', encoding='utf-8')
            return {'accepted': True, 'taskId': task_id, 'sha256': digest}

        with patch.object(producer.dsh, 'install_v4_import_path'), \
                patch.object(transfer_requests, 'local_desktop_job', return_value=nullcontext()), \
                patch.object(producer, 'current_batch_download', return_value=current), \
                patch.object(producer, 'require_download_gate'), \
                patch.object(producer, 'settled_batch_download_runner') as runner, \
                patch.object(producer, 'authorize_current_batch_download', return_value={'task_id': task_id}) as authorize, \
                patch.object(producer.dsh, 'desktop_preflight', return_value={'session': {'read_only_ready': True}}), \
                patch.object(producer.dsh, 'prepare_download', return_value={'task_id': task_id, 'sha256': digest}) as prepare, \
                patch.object(producer.dsh, 'notify_bound_task', side_effect=notify) as notify_bridge:
            runner.side_effect = ValueError('readback stale')
            self.assertFalse(producer.batch_download_dispatch_pending('parent', 'child'))
            self.assertEqual(producer.ensure_current_batch_download('parent')['dispatch_state'],
                             'awaiting_verified_download_runner')
            authorize.assert_not_called()
            runner.side_effect = None
            self.assertTrue(producer.batch_download_dispatch_pending('parent', 'child'))
            self.assertEqual(producer.ensure_current_batch_download('parent')['dispatch_state'],
                             'download_notification_accepted')
            self.assertFalse(producer.batch_download_dispatch_pending('parent', 'child'))
            self.assertEqual(producer.ensure_current_batch_download('parent')['dispatch_state'],
                             'download_notification_recorded')
        authorize.assert_called_once_with('parent')
        prepare.assert_called_once_with(task_id)
        notify_bridge.assert_called_once()

    def test_unified_output_uses_exact_version_and_name_without_category_binding(self):
        root = self.root / 'intake'
        version = 'rv_' + 'f' * 64
        intake = {'version_id': 'fixture', 'root': root.as_posix(), 'layout': producer.UNIFIED_INTAKE_LAYOUT}
        target = producer.unified_folder_path(self.root, intake, version, '源母目录')
        self.assertEqual(target, root / version / '源母目录')
        self.assertEqual(producer.intake_destination(self.root, sender, intake, target, fixed_output=target),
                         target.relative_to(self.root).as_posix())
        self.assertFalse(target.parent.exists())
        for wrong in (target.with_name('其他母目录'), root / '正常分类' / '储存' / target.name):
            with self.assertRaisesRegex(ValueError, '固定收件位置'):
                producer.intake_destination(self.root, sender, intake, wrong, fixed_output=target)
        target.mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, '已有对象'):
            producer.intake_destination(self.root, sender, intake, target, fixed_output=target)

    def test_empty_file_lists_and_unverified_folder_completion_never_close_intake(self):
        issued = self.authorize(Mock(return_value=True))
        ref = issued['authorization_ref']
        auth, _ = sender.pin(ref, CONFIRMATIONS, root=self.root)
        task, _ = sender.pin(self.transfer_ref, sender.TASKS, root=self.root)
        item = {'queue_item_id': 'wire-fixture', 'source_revision': 'sr_fixture', 'range_manifest_ref': auth['range_manifest_ref']}
        scope = {'files': [], 'destination': '/isolated', 'roots': [{}]}
        native = {'schema_version': 1, 'record_type': 'dsh_download_receipt', 'producer': 'dsh', 'task_id': issued['task_id'],
                  'session_id': self.session, 'browser_session': auth['browser_session'], 'provider': auth['download_provider'],
                  'observed_at': auth['confirmed_at'], 'acquisition_scope': 'project_folder', 'state': 'completed', 'saved': True}
        args = dict(transfer_task_ref=self.transfer_ref, expected_session=self.session, journal=self.journal)
        with patch.object(receipts, 'verified_transfer', return_value=(task, item, scope, {'母目录': '1234'})), \
                patch.object(receipts, 'local_file', side_effect=AssertionError('不得读取原件子目录')) as local:
            with self.assertRaisesRegex(ValueError, '逐文件下载范围'):
                verify_download_receipt(self.root, authorization_ref=ref, **args)
            ref = self.fixture.store(ref['path'], {**auth, 'acquisition_scope': 'project_folder'})
            path = receipts.RECEIPTS + issued['task_id'] + '.json'
            native['authorization_ref'] = ref
            observed = self.fixture.store(path, native)
            result = verify_download_receipt(self.root, authorization_ref=ref, receipt_ref=observed, **args)
            self.assertEqual(result['state'], 'awaiting_project_folder_provider')
            self.assertFalse(result['download_complete'])
            self.assertEqual(result['source_folder'], self.output)
            observed = self.fixture.store(path, {**native, 'files': []})
            with self.assertRaisesRegex(ValueError, '整项范围不同'):
                verify_download_receipt(self.root, authorization_ref=ref, receipt_ref=observed, **args)
            local.assert_not_called()
