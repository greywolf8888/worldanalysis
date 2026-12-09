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
