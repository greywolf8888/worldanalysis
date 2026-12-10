import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('workspace_storage', ROOT / '_tools/workspace_storage.py')
storage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(storage)


class StorageTests(unittest.TestCase):
    def test_budget_does_not_reserve_received_data_twice(self):
        self.assertEqual(storage.peak_budget(150, [
            {'allocation_id': 'download', 'peak_bytes': 100, 'already_allocated_bytes': 80},
            {'allocation_id': 'stream_window', 'peak_bytes': 30}], reserve_bytes=40)['required_free_bytes'], 90)
        self.assertEqual(storage.peak_budget(1000, [{'allocation_id': 'cloud_unknown', 'peak_bytes': None}])['state'], 'unknown')
        with self.assertRaises(ValueError):
            storage.peak_budget(100, [{'allocation_id': 'same', 'peak_bytes': 1}] * 2)

    def test_cloud_test_is_not_carried_to_another_account_in_the_same_browser(self):
        # Exercise the actual status projection rather than trusting browser continuity.
        with tempfile.TemporaryDirectory(dir=ROOT / '_temp', prefix='cloud-account-') as name:
            work = Path(name).resolve()
            self.assertTrue(work.is_relative_to(ROOT))
            evidence = work / '.runtime/v4-storage-audit'
            receipts = work / '_exchange/dsh/receipts'
            evidence.mkdir(parents=True)
            receipts.mkdir(parents=True)
            (evidence / 'workspace-inventory.json').write_text(json.dumps({
                'observed_at': '2026-12-01T00:00:00+00:00', 'before': {'free': 0}}), encoding='utf8')
            binding = {'browserSession': 'browser:fixture', 'accountTab': 'tab:fixture'}
            reference = {'kind': 'official_username', 'sha256': 'a' * 64,
                         'source': {'origin': 'https://passport.baidu.com', 'field_label': '用户名'}}
            current = {'cloud_submissions': 0, 'target_verified': True, 'target': '/Worldanalysis',
                       'browser_binding': binding, 'account_id_sha256': None, 'direct_children': [],
                       'account_evidence': {'account_reference': reference}}
            test = {'test_completed': True, 'target': '/Worldanalysis', 'browser_binding': binding,
                    'account_id_sha256': None, 'account_reference': reference,
                    'observed_at': '2026-12-09T00:00:00+00:00', 'empty_verified': True,
                    'other_material_changed': False, 'permanent_delete_attempted': False,
                    'recycle_bin_emptied': False, 'created_object_id': 'fixture-object',
                    'restored_object_id': 'fixture-object',
                    'final_parent_state': {'frozen_id_present': False},
                    'final_recycle_bin_state': {'same_frozen_id_visible': True}}
            def write_pointer(kind, record):
                path = receipts / (kind + '.json')
                raw = json.dumps(record).encode('utf8')
                path.write_bytes(raw)
                (evidence / (kind + '-current.json')).write_text(json.dumps({
                    'path': path.relative_to(work).as_posix(),
                    'sha256': storage.hashlib.sha256(raw).hexdigest()}), encoding='utf8')
            empty_digest = storage.hashlib.sha256(b'').hexdigest()
            cases = [
                ('same_official_username', {}, {}, True),
                ('sha256_of_empty_username', {'account_evidence': {'account_reference':
                    {**reference, 'sha256': empty_digest}}}, {'account_reference':
                    {**reference, 'sha256': empty_digest}}, False),
                ('sha256_of_empty_uid_with_different_usernames',
                    {'account_id_sha256': empty_digest, 'account_evidence': {'account_reference':
                        {**reference, 'sha256': 'b' * 64}}},
                    {'account_id_sha256': empty_digest}, False),
                ('another_account_same_browser', {'account_evidence': {'account_reference':
                    {**reference, 'sha256': 'b' * 64}}}, {}, False),
                ('current_identity_missing', {'account_evidence': {}}, {}, False),
                ('test_identity_missing', {}, {'account_reference': {}}, False),
                ('different_stable_ids', {'account_id_sha256': 'b' * 64},
                    {'account_id_sha256': 'c' * 64}, False),
                ('same_stable_id', {'account_id_sha256': 'b' * 64, 'account_evidence': {}},
                    {'account_id_sha256': 'b' * 64, 'account_reference': {}}, True),
                ('nickname_is_not_official_username', {'account_evidence': {'account_reference':
                    {**reference, 'source': {'origin': 'https://passport.baidu.com', 'field_label': '昵称'}}}}, {}, False),
                ('empty_digest_is_not_identity', {'account_evidence': {'account_reference':
                    {**reference, 'sha256': ''}}}, {'account_reference': {**reference, 'sha256': ''}}, False),
            ]
            for label, current_changes, test_changes, expected in cases:
                with self.subTest(label=label):
                    write_pointer('cloud-readback', {'result': {
                        'dedicated_storage_readback': {**current, **current_changes}}})
                    write_pointer('cloud-test', {'state': 'ready_for_review', 'result': {
                        'dedicated_storage_test': {**test, **test_changes}}})
                    report = storage.refresh_status(work)
                    self.assertEqual(report.get('cloud_empty_test', {}).get('completed', False), expected)
                    self.assertEqual(report['current_cloud']['target'], '/Worldanalysis')

    def test_unused_runtime_cleanup_is_reported_only_after_verified_removal(self):
        with tempfile.TemporaryDirectory(dir=ROOT / '_temp', prefix='runtime-cleanup-status-') as name:
            work = Path(name).resolve()
            self.assertTrue(work.is_relative_to(ROOT))
            evidence = work / '.runtime/v4-storage-audit'
            evidence.mkdir(parents=True)
            (evidence / 'workspace-inventory.json').write_text(json.dumps({
                'observed_at': '2026-12-01T00:00:00+00:00', 'before': {'free': 0}}), encoding='utf8')
            record = evidence / 'unused-dsh-runtime-cleanup.json'
            for state, absent, delta, expected in [
                ('staged', False, None, 0), ('removed_verified', False, 17, 0),
                ('removed_verified', True, None, 0), ('removed_verified', True, 17, 1),
            ]:
                with self.subTest(state=state, absent=absent, delta=delta):
                    record.write_text(json.dumps({'state': state, 'all_removed_paths_absent': absent,
                        'volume_delta_bytes': delta, 'removed_objects': 73}), encoding='utf8')
                    rows = storage.refresh_status(work)['operations']
                    self.assertEqual(len(rows), expected)
                    if rows:
                        self.assertEqual(rows[0]['title'], '未使用的程序副本')
                        self.assertEqual(rows[0]['files'], 73)
                        self.assertEqual(rows[0]['observed_volume_delta_bytes'], 17)

    def test_formal_originals_are_rejected(self):
        with self.assertRaises(ValueError):
            storage.snapshot_path(ROOT, '整理结果/课程教材/课/原始资料/a.mp4')
        with self.assertRaises(ValueError):
            storage.snapshot_path(ROOT, '_qa/obsidian-render-a')

    def test_identical_allocation_is_reused_but_same_size_different_bytes_are_preserved(self):
        with tempfile.TemporaryDirectory(dir=ROOT / '_temp', prefix='storage-guard-') as name:
            work = Path(name)
            a = work / 'obsidian-render-a/搬移后的学习库/课/原始资料/a.mp4'
            b = work / 'obsidian-render-b/搬移后的学习库/课/原始资料/a.mp4'
            a.parent.mkdir(parents=True)
            b.parent.mkdir(parents=True)
            a.write_bytes(b'original material')
            b.write_bytes(b'different content')
            import os
            os.utime(b, ns=(a.stat().st_atime_ns, a.stat().st_mtime_ns))
            facts, _ = storage.toolkit(ROOT)
            plan = work / 'plan.json'
            def write():
                plan.write_text(json.dumps({'groups': [{'keeper': {'path': a.relative_to(ROOT).as_posix(), **facts(a)},
                      'candidates': [{'path': b.relative_to(ROOT).as_posix(), **facts(b)}]}]}), encoding='utf8')
            write()
            result = storage.deduplicate(ROOT, plan, maximum_hash_bytes=100, evidence_directory=work / 'evidence',
                                         authorization_reference='isolated test fixture')
            self.assertEqual(result['replaced_files'], 0)
            self.assertEqual(b.read_bytes(), b'different content')
            b.write_bytes(a.read_bytes())
            os.utime(b, ns=(a.stat().st_atime_ns, a.stat().st_mtime_ns))
            write()
            result = storage.deduplicate(ROOT, plan, maximum_hash_bytes=100, evidence_directory=work / 'evidence-second',
                                         authorization_reference='isolated test fixture')
            self.assertEqual(result['replaced_files'], 1)
            self.assertTrue(a.samefile(b))
            self.assertEqual(b.read_bytes(), b'original material')
            previous = (work / 'evidence-second/reader-snapshot-dedup-result.json').read_bytes()
            again = storage.deduplicate(ROOT, plan, maximum_hash_bytes=100, evidence_directory=work / 'evidence-second',
                                       authorization_reference='isolated test fixture')
            self.assertTrue(again['already_completed'])
            self.assertEqual((work / 'evidence-second/reader-snapshot-dedup-result.json').read_bytes(), previous)


if __name__ == '__main__':
    unittest.main()
