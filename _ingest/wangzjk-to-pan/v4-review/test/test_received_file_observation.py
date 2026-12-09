from pathlib import Path
import stat
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from production_bridge import received_file_facts
from processing_round import project_round


class ReceiptObservationTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(dir=Path(__file__).resolve().parents[1])
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.folder = self.root / '收件/版本/课程/讲次'
        self.folder.mkdir(parents=True)
        self.rows = []
        for i in range(40):
            path = self.folder / f'{i}.txt'
            path.write_text(str(i), encoding='utf8')
            f = path.stat()
            self.rows.append({'file': path.name, 'bytes': f.st_size, 'mtime_ns': f.st_mtime_ns})

    def test_one_receipt_observation_does_not_rewalk_shared_ancestry_per_file(self):
        actual = Path.lstat
        calls = []
        def measured(path, *args, **kwargs):
            calls.append(path)
            return actual(path, *args, **kwargs)
        with patch.object(Path, 'lstat', measured):
            result = received_file_facts(self.root, self.folder, self.rows)
        self.assertEqual(result['files'], 40)
        self.assertLess(len(calls), 120)

    def test_changed_leaf_and_parent_reparse_are_rejected(self):
        (self.folder / self.rows[0]['file']).write_text('changed', encoding='utf8')
        self.assertIsNone(received_file_facts(self.root, self.folder, self.rows))
        actual = Path.lstat
        def reparse(path, *args, **kwargs):
            f = actual(path, *args, **kwargs)
            if path == self.folder:
                return SimpleNamespace(st_mode=f.st_mode, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return f
        with patch.object(Path, 'lstat', reparse):
            self.assertIsNone(received_file_facts(self.root, self.folder, self.rows))

    def test_browsing_does_not_hash_companions_but_transition_still_verifies_full_bytes(self):
        row = {'status': '已验收', 'package': str(self.root / '课包'),
               'publication': {'entry': str(self.root / '课件.md'), 'scope_status': '完整验收'}}
        helper = {'ranked_round_candidate': lambda *a: (None, {}, None, {}, {'source_folder':'收件','files':[]}, None, row, None),
                  'validate_ranked_intake': lambda *a: True,
                  'workspace_file': lambda root, relative: root / relative,
                  'validate_ranked_delivery': lambda *a: {'record_type':'ranked_course_delivery'}}
        with patch('processing_round.delivery_helper', return_value=helper), \
             patch('processing_round.received_file_facts', return_value={'files':1}), \
             patch('processing_round.read_record', return_value=({}, {})), \
             patch('processing_round.signed_reader_files', return_value={'files':1}) as reader:
            for verify in (False, True):
                result = project_round(self.root, {'record_id':'request'}, {}, {'received':True}, verify_bytes=verify)
                self.assertEqual(result['processing_round_status'], 'finished')
                self.assertEqual(reader.call_args.kwargs['verify_hashes'], verify)
            reader.return_value = {'files_needing_review':True}
            result = project_round(self.root, {'record_id':'request'}, {}, {'received':True}, verify_bytes=True)
            self.assertEqual(result['processing_round_status'], 'repair_required')


if __name__ == '__main__':
    unittest.main()
