from contextlib import closing
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sqlite3
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, call, patch
from uuid import uuid4
import course_auto_queue as queue

class CourseAutoQueueIntake(unittest.TestCase):

    def setUp(self):
        for name in ('Popen', 'run'):
            self.enterContext(patch.object(queue.subprocess, name, side_effect=AssertionError('test launched a process')))
        folder = TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(folder.cleanup)
        self.workspace = Path(folder.name).resolve()
        self.manifest = self.workspace / 'batch.json'
        self.manifest.touch()
        self.source = self.workspace / '分析目标下载地址' / '储存'
        self.version = 'rv_' + '1' * 64
        self.project_name = '课程母目录'
        self.local_name = f'{self.version}/{self.project_name}'
        self.thread = str(uuid4())
        self.queue_id = str(uuid4())
        self.executable = self.workspace / 'fixture-does-not-exist.exe'
        self.config = {'group_id': 'group', 'thread_id': self.thread, 'model': 'gpt-6.2-sol', 'reasoning_effort': 'ultra'}
        self.request = {'record_id': 'request', 'items': [{'queue_item_id': 'item', 'resource_version_id': self.version}]}
        self.second_request = {'record_id': 'second', 'items': [{'queue_item_id': 'other', 'resource_version_id': 'second-version'}]}
        self.intake = {'record_type': 'local_intake', 'state': 'matched', 'producer': 'codex-course', 'queue_item_id': 'item', 'resource_version_id': self.version, 'analysis_ready': True, 'download_complete': True, 'download_receipt_ref': {'sha256': 'receipt'}, 'source_folder': (self.source / self.local_name).relative_to(self.workspace).as_posix(), 'local_project_id': 'project', 'batch_id': 'child', 'files': [{'file': 'lesson.mp4'}]}
        order = {'queue_item_id': 'item', 'resource_version_id': self.version, 'batch_id': 'child'}
        self.row = {'status': queue.PENDING, 'ready_at': 'ready', 'id': 'project', 'sequence': 4, 'name': self.local_name, 'project_name': self.project_name, 'metadata': self.intake['files'], 'v4_order': order}
        self.selection = {**self.row, 'v4_order': dict(order), 'manifest': self.manifest.as_posix()}
        self.identity = {'request_id': 'request', 'queue_item_id': 'item', 'resource_version_id': self.version, 'local_project_id': 'project', 'manifest': str(self.manifest), 'sequence': 4, 'intake_ref': {'sha256': 'intake'}}

    def candidates(self, *, paused=False, batch=None, extra_intake=None):
        original = queue.read_record

        def read(workspace, prefix, record_id, **kwargs):
            if prefix == queue.REQUESTS:
                return (self.request, {'sha256': 'request'}) if record_id == 'request' else (self.second_request, {'sha256': 'second'})
            if prefix == queue.INTAKE:
                if record_id == 'item':
                    return (self.intake, {'sha256': 'intake'})
                return (extra_intake, {'sha256': 'second-intake'} if extra_intake else None)
            return original(workspace, prefix, record_id, **kwargs)
        group = {'record_id': 'group', 'requests': [self.request, self.second_request], 'request_refs': [{'sha256': 'request'}, {'sha256': 'second'}]}
        binding = {'state': 'observed', 'source': self.source.as_posix(), 'manifest': self.manifest}
        manifest = {'dispatch_layout': 'unified_version_container', 'projects': [self.row]}
        with patch.object(queue, 'read_record', side_effect=read), patch.object(queue, 'bound_group', return_value=(group, {})), patch.object(queue, 'batch_control_status', return_value={'paused': paused}), patch.object(queue, 'read_bindings', return_value=('observed', [binding])), patch.object(queue, 'read_object', return_value=manifest if batch is None else batch):
            return queue.candidates(self.workspace, self.config)[0]

    def test_first_intake_without_claim_order_can_follow_formal_selection(self):
        self.row.pop('v4_order')
        pending = self.candidates()
        self.assertEqual(self.identity, pending['item'][1])
        self.assertTrue(queue.matches_selection(self.selection, pending['item'][1]))
        with patch.object(queue, 'bound_codex') as codex:
            unbound = {**self.selection, 'v4_order': {}}
            self.assertEqual('not_selected', queue.enqueue(self.workspace, self.config, pending, unbound))
            codex.assert_not_called()

    def test_first_intake_rejects_mismatched_physical_path_metadata_or_layout(self):
        self.row.pop('v4_order')
        wrong_fields = {'name': 'wrong-version/课程母目录', 'project_name': '另一个课程', 'id': 'another-project', 'metadata': [{'file': 'another.mp4'}]}
        for key, value in wrong_fields.items():
            with self.subTest(field=key), patch.dict(self.row, {key: value}):
                self.assertFalse(self.candidates())
        with patch.dict(self.intake, {'source_folder': self.intake['source_folder'] + '-another'}):
            self.assertFalse(self.candidates())
        self.assertFalse(self.candidates(batch={'projects': [self.row]}))

    def test_duplicate_local_manifest_or_multiple_intakes_for_one_project_are_rejected(self):
        self.row.pop('v4_order')
        with self.assertRaisesRegex(ValueError, '多个待领取位置'):
            self.candidates(batch={'dispatch_layout': 'unified_version_container', 'projects': [self.row, self.row]})
        extra = {**self.intake, **self.second_request['items'][0]}
        with self.assertRaisesRegex(ValueError, '多个取得申请'):
            self.candidates(extra_intake=extra)

    def test_formal_consumer_can_check_first_pending_row_and_requires_active_binding(self):
        offer = {'group_id': 'group', 'course': self.identity}
        group = [('group', 'request', self.request['items'][0])]
        batch = {'dispatch_layout': 'unified_version_container', 'source': self.source.as_posix(), 'projects': [self.row]}
        order = self.row.pop('v4_order')
        with patch.object(queue, 'active_group_requests', return_value=group), patch.object(queue, 'read_record', return_value=(self.intake, self.identity['intake_ref'])), patch.object(queue, 'read_object', return_value=batch):
            self.assertEqual((self.manifest, batch, self.row), queue.course_row(self.workspace, self.config, offer))
            with patch.dict(self.intake, {'source_folder': self.intake['source_folder'] + '-wrong'}):
                with self.assertRaisesRegex(ValueError, '同版来件不符'):
                    queue.course_row(self.workspace, self.config, offer)
            self.row['status'] = queue.ACTIVE
            with self.assertRaisesRegex(ValueError, '同版来件不符'):
                queue.course_row(self.workspace, self.config, offer)
            self.row['v4_order'] = {**order, 'queue_item_id': 'wrong'}
            with self.assertRaisesRegex(ValueError, '同版来件不符'):
                queue.course_row(self.workspace, self.config, offer)
            self.row['v4_order'] = order
            self.assertEqual((self.manifest, batch, self.row), queue.course_row(self.workspace, self.config, offer))

    def work_fixture(self):
        package = self.workspace / 'work-package'
        (self.source / self.local_name).mkdir(parents=True)
        artifact = package / '.course' / 'work' / '资料' / 'fixture' / 'f000001-native-text.txt'
        offer = {'record_id': 'offer-' + 'a' * 40, 'attempt_id': 'fixture-attempt'}
        offer_ref = {'path': queue.OFFERS + offer['record_id'] + '.json', 'sha256': 'f' * 64}
        claim = {'package': str(package), 'turn_id': 'fixture-turn', 'source_sha256': 'b' * 64}
        batch = {'source': str(self.source)}
        return (offer, offer_ref, claim, batch, artifact)

    def test_first_artifact_is_written_before_child_exits_and_only_once(self):
        offer, offer_ref, claim, batch, artifact = self.work_fixture()
        clock = MagicMock(wraps=datetime)
        at = datetime(2026, 1, 1, tzinfo=timezone.utc)
        clock.now.return_value = at
        process = MagicMock(pid=42)
        process.returncode = None
        artifact.parent.mkdir(parents=True)
        previous = artifact.with_name('f000004-native-text.txt')
        previous.write_text('prior work', encoding='utf-8')
        earlier = (at - timedelta(seconds=10)).timestamp()
        os.utime(previous, (earlier, earlier))

        def wait(*, timeout=None):
            if timeout is None:
                receipt = queue.read_phase(self.workspace, offer, offer_ref, 'first_artifact')
                self.assertIsNotNone(receipt)
                self.assertIsNone(queue.read_phase(self.workspace, offer, offer_ref, 'work_exit'))
                self.assertIsNone(process.returncode)
                process.returncode = 0
                return 0
            clock.now.return_value += timedelta(seconds=timeout)
            if not artifact.exists():
                artifact.write_text('actual extraction fixture', encoding='utf-8')
                touched = clock.now.return_value.timestamp()
                os.utime(artifact, (touched, touched))
            else:
                self.assertIsNone(queue.read_phase(self.workspace, offer, offer_ref, 'first_artifact'))
            raise TimeoutExpired('fixture', timeout)
        process.wait.side_effect = wait
        wrapper = MagicMock()
        wrapper.__enter__.return_value = process
        with patch.object(queue, 'consumer_ack', return_value={'turn_id': claim['turn_id']}), patch.object(queue, 'course_command', return_value=([str(self.executable)], self.workspace)), patch.object(queue.subprocess, 'Popen', return_value=wrapper) as launch, patch.object(queue, 'datetime', clock), patch.object(queue, 'phase_record', wraps=queue.phase_record) as phases, patch.object(queue, 'verified_product', wraps=queue.verified_product) as verify:
            actual = queue.consume_work(self.workspace, self.config, offer, offer_ref, claim, batch, self.row)
            self.assertEqual(actual['state'], 'first_artifact')
            self.assertEqual(queue.consume_work(self.workspace, self.config, offer, offer_ref, claim, batch, self.row), actual)
        self.assertEqual(process.wait.call_args_list, [call(timeout=queue.WORK_ARTIFACT_POLL_SECONDS)] * 2 + [call()])
        self.assertEqual([args.args[3] for args in phases.call_args_list], ['work_intent', 'work_started', 'first_artifact', 'work_exit'])
        verify.assert_called_once()
        launch.assert_called_once()

    def test_ordinary_exit_checks_late_product_without_early_receipt(self):
        offer, offer_ref, claim, batch, artifact = self.work_fixture()
        clock = MagicMock(wraps=datetime)
        at = datetime(2026, 1, 1, tzinfo=timezone.utc)
        clock.now.return_value = at
        process = MagicMock(pid=42)
        process.returncode = None

        def wait(*, timeout=None):
            observed = queue.read_phase(self.workspace, offer, offer_ref, 'first_artifact')
            self.assertIsNone(observed)
            if process.wait.call_count == 1:
                raise TimeoutExpired('fixture', timeout)
            artifact.parent.mkdir(parents=True)
            artifact.write_text('available when the child left', encoding='utf-8')
            process.returncode = 0
            return 0
        process.wait.side_effect = wait
        wrapper = MagicMock()
        wrapper.__enter__.return_value = process
        with patch.object(queue, 'consumer_ack', return_value={'turn_id': claim['turn_id']}), patch.object(queue, 'course_command', return_value=([str(self.executable)], self.workspace)), patch.object(queue.subprocess, 'Popen', return_value=wrapper), patch.object(queue, 'datetime', clock), patch.object(queue.Path, 'glob', side_effect=PermissionError('temporary discovery failure')) as glob:
            glob.side_effect = [PermissionError('temporary discovery failure'), [artifact], []]
            actual = queue.consume_work(self.workspace, self.config, offer, offer_ref, claim, batch, self.row)
        self.assertEqual(actual['state'], 'first_artifact')
        self.assertEqual(queue.read_phase(self.workspace, offer, offer_ref, 'work_exit')['exit_code'], 0)
        self.assertEqual(process.wait.call_args_list, [call(timeout=queue.WORK_ARTIFACT_POLL_SECONDS)] * 2)

    def test_ordinary_exit_without_material_keeps_original_phase(self):
        offer, offer_ref, claim, batch, _ = self.work_fixture()
        process = MagicMock(pid=42, returncode=0)
        wrapper = MagicMock()
        wrapper.__enter__.return_value = process
        with patch.object(queue, 'consumer_ack', return_value={'turn_id': claim['turn_id']}), patch.object(queue, 'course_command', return_value=([str(self.executable)], self.workspace)), patch.object(queue.subprocess, 'Popen', return_value=wrapper) as launch:
            actual = queue.consume_work(self.workspace, self.config, offer, offer_ref, claim, batch, self.row)
        self.assertEqual(actual['state'], 'work_started')
        self.assertIsNone(queue.read_phase(self.workspace, offer, offer_ref, 'first_artifact'))
        self.assertEqual(queue.read_phase(self.workspace, offer, offer_ref, 'work_exit')['exit_code'], 0)
        process.wait.assert_called_once_with(timeout=queue.WORK_ARTIFACT_POLL_SECONDS)
        launch.assert_called_once()

    def candidates_without_patch(self, pending):
        reserved, _ = queue.read_record(self.workspace, queue.OFFERS, pending['item'][0], missing=True)
        return {} if reserved else pending
