"""Audit that the formal transfer consumes the exact linked DSH scope receipt."""

import json
from pathlib import Path
from runpy import run_path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from catalog_model import digest
from transfer_requests import (ACTIONS, CAPACITY_WARNING_BYTES, DECISIONS, DISPATCHES, RECEIPTS, REQUESTS, TASKS,
                               base_record, native_bootstrap_stop_binds, now, publish_authorized, publish_record,
                               publish_scope_successor, ranked_task_id,
                               read_record, request_status, task_record, validate_elastic_capacity)


class BoundScopeTests(unittest.TestCase):
    def test_browser_bootstrap_stop_requires_exact_runtime_scope_and_zero_effects(self):
        with TemporaryDirectory(dir=Path(__file__).resolve().parent) as scratch:
            root = Path(scratch).resolve()
            at = now()
            parent = 'transfer-' + '8' * 40
            child = ranked_task_id(parent, 1)
            scope_id = parent + '-scope'
            session = 'session-11111111-1111-4111-8111-111111111111'
            request_ref = {'path': REQUESTS + parent + '.json', 'sha256': '1' * 64}
            scope_task_ref = publish_record(root, TASKS, scope_id, task_record(scope_id, at, {
                'kind': 'dedicated_transfer_readback', 'item_rank': 1,
                'acquisition_scope': 'project_folder', 'transfer_request_ref': request_ref}))
            scope_ref = publish_record(root, RECEIPTS, scope_id, {'producer': 'dsh', 'execution_allowed': False,
                 'task_id': scope_id, 'task_sha256': scope_task_ref['sha256'], 'session_id': session})
            authorization = {'path': DECISIONS + child + '-approved.json', 'sha256': '2' * 64}
            task = task_record(child, at, {'acquisition_scope': 'project_folder', 'request_item_rank': 1,
                               'transfer_request_ref': request_ref, 'scope_receipt_ref': scope_ref},
                               session=session, authorization=authorization)
            task_ref = publish_record(root, TASKS, child, task)
            dispatch = {'taskId': child, 'sha256': task_ref['sha256'], 'sessionId': session, 'cursorBefore': 9, 'at': at}
            (root / DISPATCHES).mkdir(parents=True)
            for suffix, row in (('attempt', dispatch), ('accepted', {**dispatch, 'accepted': True})):
                (root / DISPATCHES / f'{child}.{suffix}.json').write_text(json.dumps(row), encoding='utf-8')
            _, acceptance_ref = read_record(root, DISPATCHES, child, suffix='.accepted.json')
            reason = 'ORIGINAL_BOUND_BROWSER_REQUIRED'
            facts = {
                'state': 'native_tool_stopped', 'reason': reason, 'acquisition_scope': 'project_folder',
                'item_rank': 1, 'authorization_ref': authorization, 'acceptance_ref': acceptance_ref,
                'scope_receipt_ref': scope_ref, 'observed_at': at, 'native_tool_call_count': 1,
                'native_tool_return': {'state': 'stopped', 'reason': reason, 'cloud_submissions': None,
                                       'plan_published': False, 'runner_version': '1.0.5'},
                'cloud_submissions': None, 'saved_target_object_id': None,
                **dict.fromkeys(('plan_published', 'saved_target_readback_verified', 'download_started',
                                 'prior_claim_or_journal_effect_verified', 'alternate_ui_submission_attempted',
                                 'cloud_children_accessed_by_operator', 'legacy_queue_changed_by_operator'), False),
                'postcondition_files': dict.fromkeys(('formal_plan_present', 'native_attempt_marker_present',
                                                     'native_run_receipt_present'), False),
            }
            receipt = {'schema_version': 1, 'plan_version': 'V4', 'state': 'needs_followup',
                       'record_type': 'dsh_receipt', 'producer': 'dsh', 'execution_allowed': False,
                       'cwd': str(root), 'task_id': child, 'task_sha256': task_ref['sha256'], 'session_id': session}

            def binds(**changes):
                return native_bootstrap_stop_binds(root, child, task_ref, task,
                    {**receipt, 'result': {'confirmed_transfer': {**facts, **changes}}})

            self.assertTrue(binds())
            self.assertFalse(binds(native_tool_return={**facts['native_tool_return'], 'runner_version': '1.0.4'}))
            self.assertFalse(binds(scope_receipt_ref={**scope_ref, 'sha256': 'a' * 64}))
            self.assertFalse(binds(acceptance_ref={**acceptance_ref, 'sha256': 'b' * 64}))
            self.assertFalse(binds(prior_claim_or_journal_effect_verified=True))
            self.assertFalse(binds(postcondition_files={**facts['postcondition_files'], 'native_attempt_marker_present': True}))
            (root / scope_ref['path']).write_text('{}', encoding='utf-8')
            self.assertFalse(binds())

    def test_group_target_recheck_keeps_original_scope_and_checks_zero_remote_writes(self):
        with TemporaryDirectory(dir=Path(__file__).resolve().parent) as scratch:
            workspace = Path(scratch).resolve()
            at = now()
            parent = "transfer-" + "2" * 40
            scope = parent + "-scope"
            root = {**base_record("transfer_request", parent, "await_dsh_scope", at), "order_mode": "strict",
                    "transport_first": True, "acquisition_group_id": "acquisition-group-" + "b" * 40,
                    "items": [{"item_rank": 1}]}
            request_ref = publish_record(workspace, REQUESTS, parent, root)
            task = task_record(scope, at, {"kind": "dedicated_transfer_readback", "item_rank": 1,
                                          "acquisition_scope": "project_folder", "transfer_request_ref": request_ref})
            task_ref = publish_record(workspace, TASKS, scope, task)
            proof = {"transfer_request_ref": request_ref, "account_logged_in": True, "cloud_submissions": 0,
                     "current_official_challenge_visible": False, "target_readback_verified": False, "observed_at": at}
            report = {"state": "scope_needs_followup", "scope_progress": {"project_folder_verified": True}}
            receipt = {"session_id": "original-session", "task_sha256": task_ref["sha256"], "execution_allowed": False,
                       "result": {"dedicated_transfer_readback": proof}}
            with (patch("transfer_requests.request_status", return_value=report),
                  patch("transfer_requests.scope_dispatch", return_value=("notification_accepted", "original-session")),
                  patch("grouped_acquisition.allows_group_transfer", return_value=True)):
                receipt_path = workspace / RECEIPTS / (scope + ".json")
                receipt_path.parent.mkdir(parents=True)
                proof["cloud_submissions"] = 1
                receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "零提交"):
                    publish_scope_successor(workspace, parent, scope, project_folder=True, grouped_target_recheck=True)
                proof["cloud_submissions"] = 0
                receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
                _, receipt_ref = read_record(workspace, RECEIPTS, scope)
                after = publish_scope_successor(workspace, parent, scope, project_folder=True, grouped_target_recheck=True)
                new_task, _ = read_record(workspace, TASKS, after)
                self.assertIs(new_task["execution_allowed"], False)
                self.assertEqual(new_task["inputs"], task["inputs"])
                self.assertEqual(read_record(workspace, RECEIPTS, scope)[1], receipt_ref)

    def test_register_work_order_pins_exact_turn_and_request_without_rewriting(self):
        from batch_work_order import register_user_batch_order, validate_user_batch_order

        with TemporaryDirectory(dir=Path(__file__).resolve().parent) as scratch:
            workspace = Path(scratch).resolve()
            identifier = "transfer-" + "3" * 40
            at = now()
            request = {**base_record("transfer_request", identifier, "await_dsh_scope", at),
                       "transport_first": True, "items": [{"item_rank": 1}]}
            ref = publish_record(workspace, REQUESTS, identifier, request)
            turn = {"user_thread_id": "11111111-1111-4111-8111-111111111111",
                    "user_turn_id": "22222222-2222-4222-8222-222222222222",
                    "user_message_id": "33333333-3333-4333-8333-333333333333", "confirmed_at": at}
            with self.assertRaises(ValueError):
                register_user_batch_order(workspace, {**ref, "sha256": "e" * 64}, **turn)
            self.assertFalse((workspace / DECISIONS).exists())
            saved = register_user_batch_order(workspace, ref, **turn)
            self.assertEqual(saved, register_user_batch_order(workspace, ref, **turn))
            self.assertTrue(validate_user_batch_order(workspace, ref, saved, 1, operation="download_project_folder"))
            with self.assertRaisesRegex(ValueError, "记录已有不同版本"):
                register_user_batch_order(workspace, ref, **{**turn, "user_message_id": turn["user_turn_id"]})

    def test_automatic_native_slot_without_primary_requires_exact_scope_and_settled_result(self):
        with TemporaryDirectory(dir=Path(__file__).resolve().parent) as scratch:
            root = Path(scratch).resolve()
            at = now()
            parent = 'transfer-' + '7' * 40
            child = ranked_task_id(parent, 1)
            scope = parent + '-scope'
            session = 'session-11111111-1111-4111-8111-111111111111'
            persisted = {**base_record('transfer_request', parent, 'await_dsh_scope', at), 'order_mode': 'strict',
                         'transport_first': True, 'items': [{'item_rank': 1}], 'draft_revision': 1, 'snapshot_id': 'b' * 64}
            request_ref = publish_record(root, REQUESTS, parent, persisted)
            order_id = parent + '-user-work-order'
            order_ref = publish_record(root, DECISIONS, order_id, {
                'schema_version': 1, 'record_type': 'user_batch_acquisition_order', 'producer': 'codex-control',
                'record_id': order_id, 'request_ref': request_ref, 'execution_allowed': False, 'confirmed_at': at,
                'operations': ['transfer_project_folder', 'download_project_folder'],
                'confirmation_actor': 'user', 'confirmation_channel': 'codex_direct_user_work_order',
                **dict.fromkeys(('user_thread_id', 'user_turn_id', 'user_message_id'), '11111111-1111-4111-8111-111111111111'),
            })
            authority = {'transfer_request_ref': request_ref, 'acquisition_scope': 'project_folder',
                         'current_account_ref': {'path': DECISIONS + parent + '-current-account.json', 'sha256': 'c' * 64},
                         'capacity_policy_ref': {'path': DECISIONS + parent + '-elastic-capacity.json', 'sha256': 'e' * 64}}
            scope_ref = publish_record(root, TASKS, scope, task_record(scope, at, {
                **authority, 'kind': 'dedicated_transfer_readback', 'item_rank': 1,
            }))
            receipt_scope = publish_record(root, RECEIPTS, scope, {
                'record_type': 'dsh_receipt', 'producer': 'dsh', 'task_id': scope, 'task_sha256': scope_ref['sha256'],
                'session_id': session, 'execution_allowed': False, 'state': 'needs_followup',
                'result': {'dedicated_transfer_readback': {**authority, 'cloud_submissions': 0,
                           'account_matches': True, 'current_official_challenge_visible': False}},
            })
            inputs = {**authority, 'scope_receipt_ref': receipt_scope, 'batch_order_ref': order_ref}
            decision = publish_record(root, DECISIONS, child + '-approved', {
                **inputs, 'record_type': 'user_confirmation', 'confirmation_actor': 'user',
                'execution_allowed': True, 'authorized_task_id': child,
            })
            task = task_record(child, at, {**inputs, 'kind': 'confirmed_transfer', 'request_item_rank': 1},
                               session=session, authorization=decision)
            task_ref = publish_record(root, TASKS, child, task)
            dispatches = root / DISPATCHES
            dispatches.mkdir(parents=True)

            def deliver(task_id, ref, **details):
                stamp = {'taskId': task_id, 'sha256': ref['sha256'], 'sessionId': session,
                         'cursorBefore': 7, 'at': at, **details}
                for suffix, row in (('attempt', stamp), ('accepted', {**stamp, 'accepted': True})):
                    (dispatches / f'{task_id}.{suffix}.json').write_text(json.dumps(row), encoding='utf-8')
                return {field: read_record(root, DISPATCHES, task_id, suffix=f'.{suffix}.json')[1]
                        for field, suffix in (('attemptRef', 'attempt'), ('acceptanceRef', 'accepted'))}

            deliver(scope, scope_ref, kind='dedicated_transfer_readback')
            accepted = deliver(child, task_ref)
            self.assertEqual(request_status(root, parent)['state'], 'execution_notification_accepted')
            plan = {'path': '_exchange/dsh/plans/' + child + '.json', 'sha256': 'a' * 64}
            marker = {**accepted, 'schema_version': 1, 'taskId': child, 'sessionId': session, 'taskRef': task_ref,
                      'preflightRef': receipt_scope, 'planRef': plan, 'observed_at': at}
            marker_path = dispatches / f'{child}.native-attempt.json'
            marker_path.write_text(json.dumps(marker), encoding='utf-8')
            self.assertEqual(request_status(root, parent)['state'], 'execution_reconcile_required')
            outcome = {'state': 'transferred', 'cloud_submissions': 1, 'unresolved': [], 'plan_ref': plan,
                       'observed_at': now(), 'item_rank': 1, 'acquisition_scope': 'project_folder',
                       'verified': [{'state': 'saved_root_verified', 'operation_id': 'test-op', 'target_ids': ['mother-id']}]}
            publish_record(root, RECEIPTS, child + '-native-run', {'schema_version': 1, 'plan_version': 'V4',
                'record_type': 'dsh_receipt', 'producer': 'dsh', 'state': 'completed', 'execution_allowed': True,
                'cwd': str(root), 'task_id': child, 'task_sha256': task_ref['sha256'], 'session_id': session,
                'result': {'confirmed_transfer': outcome}})
            settle = Mock(return_value=(None, None, None, {'name': 'mother-id'}))
            with patch.dict(sys.modules, {'dsh_download_authorize': SimpleNamespace(settled_transfer=settle),
                                         'dsh_dedicated': SimpleNamespace(transfer_policy=lambda: 'test-validator')}):
                marker_path.write_text(json.dumps({**marker, 'preflightRef': request_ref}), encoding='utf-8')
                self.assertEqual(request_status(root, parent)['state'], 'execution_reconcile_required')
                settle.assert_not_called()
                marker_path.write_text(json.dumps(marker), encoding='utf-8')
                self.assertEqual(request_status(root, parent)['state'], 'execution_response_received')
                settle.assert_called_once_with(root, task_ref, task, plan, 1, 'test-op', 'test-validator')
            self.assertFalse((root / RECEIPTS / (child + '.json')).exists())

    def test_native_pre_plan_handback_holds_until_an_exact_verified_first_slot(self):
        with TemporaryDirectory(dir=Path(__file__).resolve().parent) as scratch:
            root = Path(scratch).resolve()
            request_id = 'transfer-' + 'b' * 40
            scope_id = request_id + '-scope'
            at = now()
            rank = {'item_rank': 1, 'resource_version_id': 'rv_' + 'b' * 64, 'article_id': '166480'}
            request_ref = publish_record(root, REQUESTS, request_id, {
                **base_record('transfer_request', request_id, 'await_dsh_scope', at), 'order_mode': 'strict',
                'transport_first': True, 'items': [rank], 'draft_revision': 1, 'snapshot_id': 'b' * 64,
            })
            inputs = {'kind': 'dedicated_transfer_readback', 'transfer_request_ref': request_ref,
                      'item_rank': 1, 'acquisition_scope': 'project_folder'}
            publish_record(root, TASKS, scope_id, task_record(scope_id, at, inputs))
            child = ranked_task_id(request_id, 1)
            session = 'session-11111111-1111-4111-8111-111111111111'
            authorization = {'path': DECISIONS + child + '-approved.json', 'sha256': 'a' * 64}
            task = task_record(child, at, {'kind': 'confirmed_transfer', 'request_item_rank': 1,
                              'acquisition_scope': 'project_folder', 'transfer_request_ref': request_ref},
                              session=session, authorization=authorization)
            task_ref = publish_record(root, TASKS, child, task)
            storage = root / DISPATCHES
            storage.mkdir(parents=True)
            attempt = {'taskId': child, 'sha256': task_ref['sha256'], 'sessionId': session, 'cursorBefore': 42, 'at': at}
            (storage / (child + '.attempt.json')).write_text(json.dumps(attempt), encoding='utf-8')
            (storage / (child + '.accepted.json')).write_text(json.dumps({**attempt, 'accepted': True}), encoding='utf-8')
            _, acceptance_ref = read_record(root, DISPATCHES, child, suffix='.accepted.json')
            envelope = {'schema_version': 1, 'plan_version': 'V4', 'record_type': 'dsh_receipt',
                        'producer': 'dsh', 'task_id': child, 'task_sha256': task_ref['sha256'], 'session_id': session,
                        'cwd': str(root), 'state': 'needs_followup', 'execution_allowed': False}
            outcome = {'state': 'stopped', 'reason': 'NATIVE_COMPONENT_UNAVAILABLE',
                       'cloud_submissions': None, 'plan_published': False}
            observed = {**outcome, 'state': 'native_tool_stopped', 'observed_at': now(), 'item_rank': 1,
                        'acquisition_scope': 'project_folder', 'acceptance_ref': acceptance_ref,
                        'authorization_ref': authorization, 'native_tool_call_count': 1, 'native_tool_return': outcome,
                        'postcondition_files': {'formal_plan_present': False, 'native_attempt_marker_present': False,
                                                'native_run_receipt_present': False}, 'saved_target_object_id': None,
                        **dict.fromkeys(('saved_target_readback_verified', 'download_started',
                                         'prior_claim_or_journal_effect_verified', 'alternate_ui_submission_attempted',
                                         'cloud_children_accessed_by_operator', 'legacy_queue_changed_by_operator'), False)}
            primary_path = root / RECEIPTS / (child + '.json')
            def primary(proof):
                primary_path.write_text(json.dumps({**envelope, 'result': {'confirmed_transfer': proof}}), encoding='utf-8')

            primary_path.parent.mkdir(parents=True)
            primary({**observed, 'alternate_ui_submission_attempted': True})
            self.assertEqual(request_status(root, request_id)['state'], 'execution_reconcile_required')
            primary(observed)
            self.assertEqual(request_status(root, request_id)['state'], 'execution_blocked_before_save')
            original = primary_path.read_bytes()
            plan = {'path': '_exchange/dsh/plans/' + child + '.json', 'sha256': 'c' * 64}
            marker = {'taskId': child, 'taskRef': task_ref, 'sessionId': session, 'planRef': plan}
            (storage / (child + '.native-attempt.json')).write_text(json.dumps(marker), encoding='utf-8')
            self.assertEqual(request_status(root, request_id)['state'], 'execution_reconcile_required')
            publish_record(root, RECEIPTS, child + '-native-run', {
                **envelope, 'state': 'completed', 'execution_allowed': True, 'result': {'confirmed_transfer': {
                    'state': 'transferred', 'cloud_submissions': 1, 'unresolved': [], 'plan_ref': plan,
                    'verified': [{'state': 'saved_root_verified', 'operation_id': 'test-op', 'target_ids': ['exact-id']}],
                }},
            })
            settled = Mock(return_value=(None, None, None, {'root-id': 'exact-id'}))
            with patch.dict(sys.modules, {'dsh_download_authorize': SimpleNamespace(settled_transfer=settled),
                                         'dsh_dedicated': SimpleNamespace(transfer_policy=lambda: 'test-validator')}):
                self.assertEqual(request_status(root, request_id)['state'], 'execution_response_received')
            settled.assert_called_once_with(root, task_ref, task, plan, 1, 'test-op', 'test-validator')
            self.assertEqual(primary_path.read_bytes(), original)

    def test_elastic_user_policy_preserves_unknown_size_and_rejects_full_or_unverified_space(self):
        here = Path(__file__).resolve()
        engine = run_path(str(here.parents[2] / 'v4-confirmed.py'))
        with TemporaryDirectory(dir=here.parent) as scratch:
            root = Path(scratch).resolve()
            request_id = 'transfer-' + 'e' * 40
            at = now()
            roots = [{'source_id': 'test-root', 'name': 'mother', 'is_dir': True, 'size': 0}]
            version = {'resource_version_id': 'rv_' + 'a' * 64, 'article_revision': 'arv_' + 'b' * 64,
                       'article_id': '1', 'site_id': 'wangzjk.com', 'item_rank': 1}
            item = {**version, 'source_id': 'src_' + 'c' * 64, 'source_revision': 'sr_' + digest(['project_folder', roots])}
            request_ref = publish_record(root, REQUESTS, request_id, {
                **base_record('transfer_request', request_id, 'await_dsh_scope', at),
                'transport_first': True, 'order_mode': 'strict', 'items': [version],
            })
            record_id = request_id + '-elastic-capacity'
            capacity_ref = publish_record(root, DECISIONS, record_id, {
                **base_record('user_elastic_cloud_capacity', record_id, 'confirmed', at),
                'request_ref': request_ref, 'confirmation_actor': 'user', 'confirmation_channel': 'codex_direct_user_choice',
                'confirmed_at': at, 'user_message_reference': 'call_' + 'd' * 32, 'warning_free_bytes': CAPACITY_WARNING_BYTES,
            })
            unknown = {'kind': 'unknown', 'evidence_class': 'normal_ui_official_folder_size_unavailable', 'observed_at': at}
            manifest = {**item, 'record_type': 'range_manifest', 'schema_version': 1,
                        'scope': 'selected_roots_only', 'acquisition_scope': 'project_folder',
                        'share_sha256': 'f' * 64, 'roots': roots, 'root_count': 1, 'files': [],
                        'size_evidence': unknown, 'destination': '/apps/receive'}
            with self.assertRaisesRegex(ValueError, 'PROJECT_FOLDER_CAPACITY_BOUND_REQUIRED'):
                engine['range_facts'](item, manifest, acquisition_scope='project_folder', root=root)
            manifest['capacity_policy_ref'] = capacity_ref
            fact = engine['range_facts'](item, manifest, acquisition_scope='project_folder', root=root)
            self.assertIsNone(fact['bytes'])
            self.assertEqual(fact['size_evidence'], unknown)
            with self.assertRaises(ValueError):
                validate_elastic_capacity(root, request_ref, {**capacity_ref, 'sha256': 'd' * 64})
            with self.assertRaisesRegex(ValueError, 'PROJECT_FOLDER_CAPACITY_BOUND_REQUIRED'):
                engine['range_facts'](item, {**manifest, 'size_evidence': {**unknown, 'bytes': 0}},
                                      acquisition_scope='project_folder', root=root)
            native_capacity = {'allow': True, 'account_matches': True, 'capacity_region_confirmed': True,
                               'evidence_class': 'normal_ui_dom', 'source_url': 'https://pan.baidu.com/disk/main',
                               'minimum_free_bytes': CAPACITY_WARNING_BYTES, 'remaining_bytes': 200, 'observed_at': at}
            validate = engine['revalidate_capacity']
            validate(native_capacity, None, capacity_policy_ref=capacity_ref)
            validate(native_capacity, 200, capacity_policy_ref=capacity_ref)
            for candidate, budget in ((native_capacity, 201), ({**native_capacity, 'remaining_bytes': 0}, None),
                                      ({**native_capacity, 'account_matches': False}, None),
                                      ({**native_capacity, 'evidence_class': 'not-official'}, None)):
                with self.assertRaisesRegex(ValueError, 'LIVE_OFFICIAL_CLOUD_CAPACITY_UNAVAILABLE'):
                    validate(candidate, budget, capacity_policy_ref=capacity_ref)
            with self.assertRaisesRegex(ValueError, 'LIVE_EXACT_PACKAGE_CAPACITY_RESERVE'):
                validate(native_capacity, 20)

    def test_elastic_refresh_preserves_original_scope_and_new_readback_must_show_positive_space(self):
        with TemporaryDirectory(dir=Path(__file__).resolve().parent) as scratch:
            root = Path(scratch).resolve()
            request_id = 'transfer-' + 'd' * 40
            scope_id = request_id + '-scope'
            at = now()
            ordered_at = at
            rank = {'item_rank': 1, 'resource_version_id': 'rv_' + 'b' * 64, 'article_id': '166480',
                    'site_id': 'wangzjk.com', 'article_revision': 'arv_' + 'a' * 64, 'queue_item_id': 'draft_' + 'd' * 64}
            target = '/apps/sample'
            original_request = {
                **base_record('transfer_request', request_id, 'await_dsh_scope', at), 'order_mode': 'strict',
                'transport_first': True, 'items': [rank], 'receive_target': target, 'draft_revision': 1, 'snapshot_id': 'b' * 64,
            }
            request_ref = publish_record(root, REQUESTS, request_id, original_request)
            initial = task_record(scope_id, at, {'kind': 'dedicated_transfer_readback', 'transfer_request_ref': request_ref,
                                                'item_rank': 1, 'acquisition_scope': 'project_folder'})
            initial_ref = publish_record(root, TASKS, scope_id, initial)
            session = 'session-11111111-1111-4111-8111-111111111111'
            dispatches = root / DISPATCHES
            dispatches.mkdir(parents=True)

            def observe(scope, task_ref, **extra):
                witnessed = {'taskId': scope, 'sha256': task_ref['sha256'], 'kind': 'dedicated_transfer_readback',
                             'sessionId': session}
                (dispatches / (scope + '.attempt.json')).write_text(json.dumps(witnessed), encoding='utf-8')
                (dispatches / (scope + '.accepted.json')).write_text(json.dumps({**witnessed, 'accepted': True}), encoding='utf-8')
                proof = {'transfer_request_ref': request_ref, 'acquisition_scope': 'project_folder', 'observed_at': at,
                         'cloud_submissions': 0, 'item_results': [{**rank, 'project_folder_visible': True}], **extra}
                return publish_record(root, RECEIPTS, scope, {'record_type': 'dsh_receipt', 'producer': 'dsh',
                    'task_id': scope, 'task_sha256': task_ref['sha256'], 'session_id': session, 'state': 'needs_followup',
                    'execution_allowed': False, 'result': {'dedicated_transfer_readback': proof}})

            observe(scope_id, initial_ref)
            name = request_id + '-elastic-capacity'
            rule = publish_record(root, DECISIONS, name, {
                **base_record('user_elastic_cloud_capacity', name, 'confirmed', at),
                'request_ref': request_ref, 'confirmation_actor': 'user', 'confirmation_channel': 'codex_direct_user_choice',
                'confirmed_at': at, 'user_message_reference': 'call_' + 'a' * 32, 'warning_free_bytes': CAPACITY_WARNING_BYTES,
            })
            successor = publish_scope_successor(root, request_id, scope_id, project_folder=True, capacity_policy_ref=rule)
            self.assertEqual(read_record(root, TASKS, scope_id), (initial, initial_ref))
            next_row, next_ref = read_record(root, TASKS, successor)
            self.assertEqual(next_row['inputs']['capacity_policy_ref'], rule)
            at = now()
            size = {'kind': 'unknown', 'evidence_class': 'normal_ui_official_folder_size_unavailable', 'observed_at': at}
            proof = {'allow': True, 'account_matches': True, 'capacity_region_confirmed': True,
                     'evidence_class': 'normal_ui_dom', 'source_url': 'https://pan.baidu.com/disk/main',
                     'minimum_free_bytes': CAPACITY_WARNING_BYTES, 'remaining_bytes': 200, 'observed_at': at}
            manifest_ref = {'path': '_exchange/dsh/catalog/mother.json', 'sha256': 'a' * 64}
            receipt = observe(successor, next_ref, capacity_policy_ref=rule, capacity=proof,
                              item_results=[{**rank, 'project_folder_visible': True, 'size_evidence': size}],
                              range_manifests=[manifest_ref], target=target, account_matches=True, target_readback_verified=True)
            report = request_status(root, request_id)
            self.assertTrue(report['scope_progress']['whole_folder_size_missing'])
            self.assertTrue(report['scope_progress']['cloud_capacity_warning'])
            self.assertTrue(report['scope_project_folder_reviewable'])
            order_id = request_id + '-user-work-order'
            order = {'schema_version': 1, 'record_type': 'user_batch_acquisition_order', 'producer': 'codex-control',
                     'record_id': order_id, 'request_ref': request_ref, 'execution_allowed': False, 'confirmed_at': ordered_at,
                     'operations': ['transfer_project_folder', 'download_project_folder'],
                     'confirmation_actor': 'user', 'confirmation_channel': 'codex_direct_user_work_order',
                     **{key: '11111111-1111-4111-8111-111111111111' for key in ('user_thread_id', 'user_turn_id', 'user_message_id')}}
            order_ref = publish_record(root, DECISIONS, order_id, order)
            items = [{**rank, 'source_id': 'src_' + 'c' * 64, 'source_revision': 'sr_' + 'd' * 64,
                      'range_manifest_ref': manifest_ref, 'receive_target': target, 'transfer_task_id': request_id + '-1'}]
            selection = {'request': original_request, 'request_ref': request_ref, 'receipt_ref': receipt,
                         'items': items, 'target': target, 'total_bytes': None, 'acquisition_scope': 'project_folder',
                         'capacity_policy_ref': rule, 'scope_observed_at': at}
            publish_authorized(root, request_id, selection, session=session, intake={'root': 'test-only'},
                               confirmation_channel='codex_user_batch_order', expected_item_rank=1,
                               acquisition_scope='project_folder', batch_order_ref=order_ref)
            child = ranked_task_id(request_id, 1)
            task, _ = read_record(root, TASKS, child)
            decision, _ = read_record(root, DECISIONS, child + '-approved')
            self.assertEqual(task['inputs']['batch_order_ref'], order_ref)
            self.assertEqual(decision['confirmed_at'], ordered_at)
            self.assertEqual(decision['scope_activation_at'], at)
            self.assertEqual(request_status(root, request_id)['state'], 'project_folder_authorized')
            engine = run_path(str(Path(__file__).resolve().parents[2] / 'v4-confirmed.py'))
            engine['web_intent_binds'](task, decision, items, root)
            with self.assertRaisesRegex(ValueError, 'FROZEN_CAPACITY_POLICY_CHANGED'):
                engine['web_intent_binds'](task, {**decision, 'capacity_policy_ref': None}, items, root)

    def test_formal_transfer_accepts_only_the_linked_and_received_successor(self):
        here = Path(__file__).resolve()
        policy = run_path(str(here.parents[2] / 'v4-confirmed.py'))
        with TemporaryDirectory(dir=here.parent) as scratch:
            root = Path(scratch).resolve()
            request_id = 'transfer-' + 'a' * 40
            initial = request_id + '-scope'
            session = 'session-11111111-1111-4111-8111-111111111111'
            stamp = now()
            item = {key: 'same-' + key for key in ('resource_version_id', 'site_id', 'article_id',
                                                    'article_revision', 'queue_item_id')}
            item['item_rank'] = 1
            target = '/apps/sample-target'
            request = {**base_record('transfer_request', request_id, 'await_dsh_scope', stamp),
                       'items': [item], 'receive_target': target, 'order_mode': 'strict',
                       'draft_revision': 1, 'snapshot_id': 'a' * 64}
            request_ref = publish_record(root, REQUESTS, request_id, request)
            scope_inputs = {'kind': 'dedicated_transfer_readback', 'transfer_request_ref': request_ref}
            initial_ref = publish_record(root, TASKS, initial, task_record(initial, stamp, scope_inputs))
            dispatches = root / DISPATCHES
            dispatches.mkdir(parents=True)

            def dispatch(scope, scope_ref, *, accepted):
                witness = {'taskId': scope, 'sha256': scope_ref['sha256'], 'kind': 'dedicated_transfer_readback',
                           'sessionId': session}
                (dispatches / (scope + '.attempt.json')).write_text(json.dumps(witness), encoding='utf-8')
                path = dispatches / (scope + '.accepted.json')
                if accepted:
                    path.write_text(json.dumps({**witness, 'accepted': True}), encoding='utf-8')
                return path

            def receipt(scope, scope_ref, state, manifests):
                return publish_record(root, RECEIPTS, scope, {
                    'record_type': 'dsh_receipt', 'producer': 'dsh', 'task_id': scope, 'session_id': session,
                    'state': state, 'execution_allowed': False, 'task_sha256': scope_ref['sha256'],
                    'result': {'dedicated_transfer_readback': {
                        'transfer_request_ref': request_ref, 'target': target, 'range_manifests': manifests,
                        'observed_at': stamp, 'cloud_submissions': 0,
                    }},
                })

            dispatch(initial, initial_ref, accepted=True)
            receipt(initial, initial_ref, 'needs_followup', [])
            successor = publish_scope_successor(root, request_id, initial)
            _, successor_ref = read_record(root, TASKS, successor)
            manifest_ref = {'path': '_exchange/dsh/catalog/doc.json', 'sha256': 'e' * 64}
            scope_receipt_ref = receipt(successor, successor_ref, 'ready_for_review', [manifest_ref])
            intent = {'transfer_request_ref': request_ref, 'scope_receipt_ref': scope_receipt_ref,
                      'receive_target': target}
            task = task_record(request_id, stamp, {**intent, 'kind': 'confirmed_transfer'}, session=session)
            decision = {**intent, 'order_mode': 'strict'}
            items = [{**item, 'range_manifest_ref': manifest_ref, 'receive_target': target}]

            dispatch(successor, successor_ref, accepted=False)
            with self.assertRaisesRegex(ValueError, 'FROZEN_BROWSER_SCOPE_DISPATCH_REQUIRED'):
                policy['web_intent_binds'](task, decision, items, root)
            accepted = dispatch(successor, successor_ref, accepted=True)
            policy['web_intent_binds'](task, decision, items, root)
            with self.assertRaisesRegex(ValueError, 'FROZEN_BROWSER_SCOPE_CHANGED'):
                policy['web_intent_binds'](task, decision, [{**items[0], 'receive_target': '/apps/other'}], root)

            original = accepted.read_text(encoding='utf-8')
            accepted.write_text(json.dumps({**json.loads(original), 'sha256': '0' * 64}), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'FROZEN_BROWSER_SCOPE_DISPATCH_REQUIRED'):
                policy['web_intent_binds'](task, decision, items, root)
            accepted.write_text(original, encoding='utf-8')

            (root / ACTIONS / (initial + '-next.json')).unlink()
            with self.assertRaisesRegex(ValueError, 'FROZEN_BROWSER_SCOPE_TASK_REQUIRED'):
                policy['web_intent_binds'](task, decision, items, root)


if __name__ == '__main__':
    unittest.main()
