from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import runpy
from shutil import copyfile
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

REVIEW = Path(__file__).resolve().parents[1]
WORKSPACE = REVIEW.parents[2]
sys.path.insert(0, str(REVIEW))

from catalog_model import compact, digest
from course_followups import CourseFollowups, REGISTRY, active_handoff, binding_for, related_followups, verified_bindings


class CourseFollowupsTest(unittest.TestCase):
    def test_catalog_index_drops_if_registry_changes_during_download_verification(self):
        with TemporaryDirectory(dir=WORKSPACE / '.runtime') as scratch:
            self.workspace = Path(scratch).resolve()
            self.write(REGISTRY, {'schema': 1, 'root': str(self.workspace / '分析目标下载地址'),
                'v4_handoff': {'plans': {'plan': {}}, 'intakes': {'intake': {}}}})
            followups = CourseFollowups(self.workspace)
            registry = self.workspace / REGISTRY

            def index_from_stale_registry(*args, **kwargs):
                registry.write_bytes(registry.read_bytes() + b' ')
                return {('catalog-item',): {'local_project_id': 'project'}}

            with patch('course_followups.active_handoff', return_value={'loaded': True}), \
                    patch('course_followups.verified_bindings', side_effect=index_from_stale_registry):
                self.assertEqual(followups.read(), {})
                self.assertIsNone(followups.stamp)

    def write(self, relative, value):
        path = self.workspace / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = compact(value)
        path.write_bytes(raw)
        return {'path': relative, 'sha256': sha256(raw).hexdigest()}

    def receipt(self, kind, record_id, producer, state):
        return {'schema_version': 1, 'record_type': kind, 'record_id': record_id,
                'producer': producer, 'state': state, 'execution_allowed': True,
                'revision': 1, 'observed_at': '2026-11-28T04:00:00+08:00'}

    def test_verified_intake_survives_root_alias_only_with_exact_edition(self):
        handoff = active_handoff(WORKSPACE) or runpy.run_path(str(WORKSPACE / '_tools/course_production/handoff_order.py'))
        self.assertTrue(handoff, 'production handoff validator required for this test')
        with TemporaryDirectory(dir=REVIEW / 'test') as scratch:
            self.workspace = Path(scratch).resolve()
            legacy_session = 'session-77777777-7777-4777-8777-777777777777'
            self.write(handoff['LEGACY_CONTROL_BINDING'], {'schema_version': 1,
                'workspace_id': '11111111-1111-4111-8111-111111111111',
                'primary_session_id': legacy_session, 'sessions': {legacy_session: 'Synthetic coordinator'}})
            v4_branch = self.workspace / '_ingest/wangzjk-to-pan'
            v4_branch.mkdir(parents=True)
            copyfile(REVIEW.parent / 'v4-confirmed.py', v4_branch / 'v4-confirmed.py')
            self.addCleanup(sys.path.remove, str(REVIEW.parent))
            sys.path.insert(0, str(REVIEW.parent))
            root = {'name': '原始课包', 'source_id': '123', 'is_dir': True, 'size': 0}
            files = [{'file': '原始课包/讲义.pdf', 'bytes': 128}]
            metadata = [{'file': '讲义.pdf', 'bytes': 128, 'mtime_ns': 42}]
            key = 'f' * 64
            version = 'rv_' + digest(['unverified_article_reference', ['wangzjk.com', '10', [key]]])
            identity = {'resource_version_id': version, 'site_id': 'wangzjk.com', 'article_id': '10',
                        'article_revision': 'arv_' + 'a' * 64, 'source_id': 'src_' + key,
                        'source_revision': 'sr_' + digest([[root], ['原始课包'], files])}
            manifest = self.write('_exchange/dsh/catalog/range.json', {
                **identity, 'schema_version': 1, 'record_type': 'range_manifest', 'scope': 'recursive',
                'complete_recursive': True, 'root_count': 1, 'roots': [root], 'directories': ['原始课包'],
                'files': files, 'share_sha256': 'b' * 64,
                'recursive_evidence': 'normal_ui_exact_directory_listing', 'destination': '/测试目录',
            })
            item = {**identity, 'queue_item_id': 'one', 'transfer_task_id': 'transfer', 'item_rank': 1,
                    'range_manifest_ref': manifest}
            order = {'batch_id': 'batch', 'order_revision': 1, 'confirmation_seq': 1,
                     'confirmed_at': '2026-11-28T04:00:00+08:00', 'order_mode': 'ready_ordered',
                     'selection_sha256': handoff['selection_sha']([item])}
            order_evidence = {**order, 'ordered_items_sha256': handoff['ordered_items_sha']([item])}
            selection = self.write('_exchange/control/decisions/selection.json', {
                **self.receipt('frozen_transfer_selection', 'selection', 'codex-control', 'frozen'),
                **order_evidence, 'items': [item],
            })
            decision = self.write('_exchange/control/decisions/decision.json', {
                **self.receipt('user_confirmation', 'decision', 'codex-control', 'confirmed'), **order_evidence,
                'confirmation_actor': 'user', 'authorized_task_id': 'task', 'frozen_selection_ref': selection,
                'operation': 'one_bounded_normal_baidu_ui_transfer_batch',
                'user_message_reference': 'isolated contract fixture',
            })
            task = self.write('_exchange/control/tasks/task.json', {
                **self.receipt('control_task', 'task', 'codex-control', 'ready'), 'task_id': 'task',
                'plan_version': 'V4', 'target_session_id': legacy_session,
                'authorization_ref': decision, 'inputs': {'frozen_selection_ref': selection},
            })
            approval = self.write('_exchange/dsh/authorizations/approval.json', {
                **self.receipt('user_confirmation', 'approval', 'dsh-ui', 'confirmed'), **order_evidence,
                'confirmation_actor': 'user', 'control_decision_ref': decision,
                'confirmation_channel': 'codex_control_record_of_actual_user_reply',
            })
            plan = {**self.receipt('confirmed_plan', 'batch', 'dsh', 'confirmed'), **order,
                    'authorization_ref': approval, 'confirmation_task_ref': task, 'items': [item]}
            self.write('_exchange/dsh/plans/batch.json', plan)
            project_id = 'p1'
            source = self.workspace / '分析目标下载地址/02/储存'
            vault = self.workspace / '分析目标下载地址/02/分析结果'
            folder = source / '手动下载文件夹'
            intake = {**self.receipt('local_intake', 'one', 'codex-course', 'matched'),
                      'queue_item_id': 'one', 'batch_id': 'batch', 'accepted_order_revision': 1,
                      'range_manifest_ref': manifest, 'local_project_id': project_id,
                      'source_folder': folder.relative_to(self.workspace).as_posix(),
                      'files': metadata, 'analysis_ready': True, 'download_complete': True,
                      **{field: identity[field] for field in ('resource_version_id', 'source_id', 'source_revision')}}
            self.write('_exchange/codex/intake/one.json', intake)
            batch_path = '整理结果/batch.json'
            batch = {'source': str(source), 'vault': str(vault),
                     'projects': [{'id': project_id, 'name': folder.name, 'metadata': metadata}]}
            self.write(batch_path, batch)
            registry = {'bindings': {'02': {'source': str(source), 'vault': str(vault),
                         'manifest': str(self.workspace / batch_path)}}, 'v4_handoff': {
                             'plans': {'batch': plan}, 'intakes': {'one': intake},
                         }}
            index = verified_bindings(self.workspace, registry, handoff)
            row = {'id': version, 'site_id': 'wangzjk.com', 'article_id': '10',
                   'article_revision': identity['article_revision']}
            expected = {'local_project_id': project_id, 'intake_download_complete': True}
            self.assertEqual(binding_for(index, row), expected)
            binding_path = self.workspace / handoff['LEGACY_CONTROL_BINDING']
            trusted_binding = binding_path.read_bytes()
            alternate = 'session-88888888-8888-4888-8888-888888888888'
            self.write(handoff['LEGACY_CONTROL_BINDING'], {'schema_version': 1,
                'workspace_id': '11111111-1111-4111-8111-111111111111',
                'primary_session_id': alternate, 'sessions': {alternate: 'Another synthetic coordinator'}})
            self.assertEqual(verified_bindings(self.workspace, registry, handoff), {})
            binding_path.unlink()
            self.assertEqual(verified_bindings(self.workspace, registry, handoff), {})
            binding_path.write_bytes(trusted_binding)
            alias = 'rv_' + digest([key, 'selected_roots_only', [['123', '原始课包', True, 0]]])
            self.assertEqual(binding_for(index, {**row, 'id': alias}), expected)
            self.assertIsNone(binding_for(index, {**row, 'id': alias, 'article_revision': 'arv_' + 'c' * 64}))
            self.assertIsNone(binding_for(index, {**row, 'action_pending': True}))

            production = Path(handoff['__file__']).parent
            with patch.object(sys, 'path', [str(production), *sys.path]):
                resolver = runpy.run_path(str(production / 'analysis_priority_order.py'))['resolved_priorities']
            formal_row = {'id': project_id}
            submitted_entry = {'kind': 'article', 'resource_id': alias, 'site_id': row['site_id'],
                               'article_id': row['article_id'], 'article_revision': row['article_revision'],
                               'key': 'article:wangzjk.com:10'}
            submitted = {'entries': [submitted_entry], 'revision': 4, 'event_id': 'explicit-order'}
            planned = [SimpleNamespace(ready=True, row=formal_row, item=item, plan=plan)]
            ready = lambda binding, selected_row: True
            self.assertEqual(resolver(submitted, [({}, formal_row)], planned, ready, self.workspace)
                             [project_id]['rank'], 1)
            submitted_entry['article_revision'] = 'arv_' + 'c' * 64
            self.assertEqual(resolver(submitted, [({}, formal_row)], planned, ready, self.workspace), {})

            blocked = deepcopy(registry)
            blocked['v4_handoff']['blocked'] = {'one': '已回收'}
            self.assertEqual(verified_bindings(self.workspace, blocked, handoff), {})
            decision_path = self.workspace / decision['path']
            unmodified = decision_path.read_bytes()
            decision_path.write_bytes(unmodified + b' ')
            self.assertEqual(verified_bindings(self.workspace, registry, handoff), {})
            decision_path.write_bytes(unmodified)
            self.write(batch_path, {**batch, 'projects': [{**batch['projects'][0], 'metadata': []}]})
            self.assertEqual(verified_bindings(self.workspace, registry, handoff), {})
            self.write(batch_path, batch)
            (self.workspace / '_exchange/codex/intake/one.json').unlink()
            self.assertEqual(verified_bindings(self.workspace, registry, handoff), {})

    def test_candidates_use_current_catalog_relations_without_execution_fields(self):
        ordinary = {'id': 'project', 'article_key': 'site:10', 'article_revision': 'revision',
                    'title': '可核对的原发布', 'source_path': 'internal', 'scope': 'recursive'}
        detail = {'other_sources': [ordinary, {**ordinary, 'action_pending': True}],
                  'other_versions': [{**ordinary, 'article_revision': 'another'}]}
        first, second = related_followups(detail)
        self.assertEqual(set(first), {'id', 'article_key', 'article_revision', 'title', 'relation'})
        self.assertEqual(first['relation'], 'same_edition_source')
        self.assertEqual(second['relation'], 'different_edition')

    def test_project_folder_without_verified_completion_does_not_create_a_catalog_link(self):
        handoff = active_handoff(WORKSPACE)
        with TemporaryDirectory(dir=WORKSPACE / '.runtime') as scratch:
            self.workspace = Path(scratch).resolve()
            source = self.workspace / '分析目标下载地址/02/储存'
            vault = self.workspace / '分析目标下载地址/02/分析结果'
            metadata = [{'file': '未核整包.zip', 'bytes': 128, 'mtime_ns': 42}]
            item = {'queue_item_id': 'one', 'resource_version_id': 'fixture-version',
                    'source_id': 'fixture-source', 'source_revision': 'fixture-revision',
                    'article_revision': 'arv_' + 'b' * 64,
                    'range_manifest_ref': {'path': '_exchange/dsh/catalog/fixture.json', 'sha256': 'a' * 64}}
            plan = {'batch_id': 'batch', 'order_revision': 1, 'confirmation_task_ref': {},
                    'acquisition_scope': 'project_folder', 'items': [item]}
            plan['confirmation_task_ref'] = self.write('_exchange/control/tasks/fixture.json', {'known': True})
            self.write('_exchange/dsh/plans/batch.json', plan)
            auth_ref = {'path': '_exchange/control/download-authorizations/one.json', 'sha256': 'a' * 64}
            receipt_ref = {'path': '_exchange/dsh/download-receipts/one.json', 'sha256': 'b' * 64}
            intake = {**self.receipt('local_intake', 'one', 'codex-course', 'matched'),
                      **{field: item[field] for field in ('queue_item_id', 'resource_version_id', 'source_id',
                                                         'source_revision', 'range_manifest_ref')},
                      'local_project_id': 'project', 'batch_id': 'batch', 'accepted_order_revision': 1,
                      'source_folder': '分析目标下载地址/02/储存/项目', 'files': metadata,
                      'download_complete': True, 'analysis_ready': True,
                      'download_authorization_ref': auth_ref, 'download_receipt_ref': receipt_ref}
            self.write('_exchange/codex/intake/one.json', intake)
            batch = self.write('整理结果/batch.json', {'source': str(source), 'vault': str(vault),
                               'projects': [{'id': 'project', 'name': '项目', 'metadata': metadata}]})
            registry = {'bindings': {'02': {'source': str(source), 'vault': str(vault),
                        'manifest': str(self.workspace / batch['path'])}},
                        'v4_handoff': {'plans': {'batch': plan}, 'intakes': {'one': intake}}}
            verifier = Mock(side_effect=ValueError('没有已验证的整项落盘'))
            recursive = Mock(side_effect=AssertionError('不得把母目录作为递归文件清单'))
            checks = {**handoff, 'check_confirmation': Mock(), 'verify_intake_download': verifier, 'load_range': recursive}
            self.assertEqual(verified_bindings(self.workspace, registry, checks), {})
            verifier.assert_called_once_with(self.workspace, plan, item, intake)
            recursive.assert_not_called()


if __name__ == '__main__':
    unittest.main()
