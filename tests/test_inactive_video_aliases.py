"""Small real NTFS files exercise the closed-isolation conversion gates."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT.parent.parent if ROOT.parent.name == '.runtime' else ROOT
sys.path.insert(0, str(WORKSPACE / '.runtime/course-production-worktree/_tools/course_production'))
spec = importlib.util.spec_from_file_location('alias_storage_test', ROOT / '_tools/workspace_storage.py')
storage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(storage)
from storage_inventory import open_facts


@unittest.skipUnless(os.name == 'nt', 'NTFS identity and sharing semantics')
class InactiveAliasTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=WORKSPACE / '_temp', prefix='inactive-alias-test-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.data = b'original immutable video fixture' * 200
        self.digest = hashlib.sha256(self.data).hexdigest()
        self.roots = [self.root / '_qa' / str(i) / 'course/原始资料' for i in range(3)]
        for p in self.roots:
            p.mkdir(parents=True)
        self.aliases = [p / 'a.mp4' for p in self.roots]
        self.aliases[0].write_bytes(self.data)
        for p in self.aliases[1:]:
            os.link(self.aliases[0], p)
        self.keeper = self.root / '整理结果/课程教材/course/原始资料/a.mp4'
        self.keeper.parent.mkdir(parents=True)
        self.keeper.write_bytes(self.data)
        self.plan = self.root / 'plan.json'
        self.review = self.root / 'review.json'
        self.out = self.root / '_exchange/codex/cleanup/inactive-source-aliases/fixture'
        intake = {'sources': [{'file': 'a.mp4', 'bytes': len(self.data), 'sha256': self.digest}]}
        old = self.root / 'old-intake.json'
        current = self.keeper.parent.parent / '.course/ledger/intake.json'
        self.write(old, intake)
        self.write(current, intake)
        self.write(self.plan, {'sequence': 81, 'old_isolation_intake': self.ref(old),
                              'current_formal_intake': self.ref(current),
                              'allowed_inactive_roots': [str(p) for p in self.roots], 'files': [{
                                  'name': 'a.mp4', 'expected_sha256': self.digest,
                                  'keeper': {'path': str(self.keeper), **open_facts(self.keeper)},
                                  'candidate_allocation': open_facts(self.aliases[0]),
                                  'all_candidate_aliases': [str(p) for p in self.aliases]}]})
        self.author = self.root / 'author.json'
        self.write(self.author, {'metadata_candidates': self.ref(self.plan),
                                'this_chat_has_active_write': False,
                                'requires_independent_physical_allocation_for_current_author_task': False})
        self.write(self.root / '整理结果/生产控制/上线状态.json',
                   {'test_thread': 'independent-test-role', 'analysis_thread': 'analysis-role'})
        self.readers = []
        for material in self.roots[1:]:
            course = material.parent
            note = course / '课件/课.md'
            note.parent.mkdir()
            note.write_text('# Original old reading fixture\n', encoding='utf-8')
            self.readers.append({'course': str(course), 'note': '课件/课.md',
                                 'body_sha256': self.ref(note)['sha256'], 'images': 0, 'raw_links': 1})
        self.write(self.review, {'kind': 'exact_inactive_source_aliases_review', 'decision': '通过',
                                'reviewer': {'role': '测试agent', 'thread_id': 'independent-test-role',
                                             'reviewed_at': '2026-12-09T00:00:00+08:00'},
                                'approved_plan_sha256': self.ref(self.plan)['sha256'],
                                'executor_sha256': self.ref(ROOT / '_tools/workspace_storage.py')['sha256'],
                                'preserve_all_paths_and_bytes': True,
                                'no_active_writes_or_physical_independence_required': True,
                                'author_dependency': self.ref(self.author), 'required_readers': self.readers})

    @staticmethod
    def write(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')

    @staticmethod
    def ref(path):
        return {'path': str(path), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}

    def run_phase(self, phase, budget=1_000_000):
        return storage.inactive_aliases(self.root, self.plan, review=self.review, phase=phase,
                                       maximum_hash_bytes=budget, evidence_directory=self.out,
                                       authorization_reference='only disposable isolated test fixture',
                                       executable=Path('unused-by-mocked-reader'))

    def reader(self, course, manifest, output, executable):
        body = course / manifest['note']
        self.write(output, {'checks': [{'document_sha256': self.ref(body)['sha256'], 'mode': 'preview',
                                       'images': [], 'rawLinks': 1, 'missingRawLinks': [],
                                       'horizontalOverflow': False, 'reopened': True, 'reachedBottom': True}]})

    def test_keeper_seal_blocks_writes_but_allows_alias_rename(self):
        alias = self.keeper.with_name('temporary-link')
        os.link(self.keeper, alias)
        identity = {**open_facts(self.keeper), 'path': str(self.keeper), 'sha256': self.digest}
        with storage.sealed_video(identity):
            with self.assertRaises(PermissionError):
                self.keeper.open('wb')
            alias.rename(alias.with_name('renamed-link'))
        self.assertEqual(self.keeper.read_bytes(), self.data)

    def test_conversion_keeps_old_allocation_until_native_reading_then_releases_it(self):
        before_id = open_facts(self.aliases[0])['file_id']
        stage = self.run_phase('stage')
        custody = Path(stage['groups'][0]['custody'])
        self.assertEqual(stage['actual_release_bytes'], 0)
        self.assertEqual(open_facts(custody)['hardlinks'], 1)
        self.assertEqual(open_facts(custody)['file_id'], before_id)
        self.assertTrue(all(p.samefile(self.keeper) for p in self.aliases))
        with patch('preservation.run_isolated_reader', side_effect=self.reader) as reader:
            result = self.run_phase('finalize')
        self.assertEqual(reader.call_count, 4)
        self.assertEqual(result['state'], 'verified')
        self.assertEqual(result['media_copies_created'], 0)
        self.assertFalse(custody.exists())
        self.assertTrue(all(p.read_bytes() == self.data for p in self.aliases))
        operation = storage.inactive_alias_operation(self.root, self.out / 'inactive-source-alias-result.json')
        self.assertEqual(operation['files'], 1)
        self.assertEqual(operation['preserved_aliases'], 3)
        (self.out / 'post-reader-0.json').write_text('{}', encoding='utf-8')
        self.assertIsNone(storage.inactive_alias_operation(self.root,
                          self.out / 'inactive-source-alias-result.json'))
        with self.assertRaises(ValueError):
            self.run_phase('finalize')

    def test_unlisted_alias_and_small_budget_stop_before_any_mutation(self):
        extra = self.root / 'outside-approved-roots.mp4'
        os.link(self.aliases[0], extra)
        with self.assertRaises(ValueError):
            self.run_phase('stage')
        self.assertFalse((self.out / 'inactive-source-alias-stage.json').exists())
        self.assertFalse(list(self.out.glob('custody-*.mp4')))
        extra.unlink()
        with self.assertRaises(ValueError):
            self.run_phase('stage', budget=1)
        self.assertFalse((self.out / 'inactive-source-alias-stage.json').exists())
        self.assertEqual(open_facts(self.aliases[0])['hardlinks'], 3)

    def test_wrong_retained_bytes_preserve_every_original_and_custody(self):
        saved = self.keeper.stat()
        self.keeper.write_bytes(b'x' * len(self.data))
        os.utime(self.keeper, ns=(saved.st_atime_ns, saved.st_mtime_ns))
        with self.assertRaises(ValueError):
            self.run_phase('stage')
        self.assertTrue(all(p.read_bytes() == self.data for p in self.aliases))
        self.assertEqual((self.out / 'custody-0000.mp4').read_bytes(), self.data)
        state = json.loads((self.out / 'inactive-source-alias-stage.json').read_text('utf-8'))
        self.assertEqual(state['state'], 'failed_preserved_requires_reconciliation')

    def test_wrong_book_readback_never_releases_custody(self):
        stage = self.run_phase('stage')
        def wrong_reader(course, manifest, output, executable):
            self.reader(course, manifest, output, executable)
            d = json.loads(output.read_text('utf-8'))
            d['checks'][0]['document_sha256'] = '0' * 64
            self.write(output, d)
        with patch('preservation.run_isolated_reader', side_effect=wrong_reader):
            with self.assertRaises(ValueError):
                self.run_phase('finalize')
        self.assertTrue(Path(stage['groups'][0]['custody']).exists())
        self.assertFalse((self.out / 'inactive-source-alias-result.json').exists())

    def test_failed_post_reading_can_only_repeat_reading_without_another_delete(self):
        self.run_phase('stage')
        calls = 0
        def failed_post(course, manifest, output, executable):
            nonlocal calls
            calls += 1
            self.reader(course, manifest, output, executable)
            if calls == 3:
                d = json.loads(output.read_text('utf-8'))
                d['checks'][0]['reachedBottom'] = False
                self.write(output, d)
        with patch('preservation.run_isolated_reader', side_effect=failed_post):
            with self.assertRaises(ValueError):
                self.run_phase('finalize')
        result = json.loads((self.out / 'inactive-source-alias-result.json').read_text('utf-8'))
        self.assertEqual(result['state'], 'released')
        self.assertFalse((self.out / 'custody-0000.mp4').exists())
        with patch('preservation.run_isolated_reader', side_effect=self.reader), \
                patch('preservation_delivery.remove_exact_windows_file') as remove:
            self.assertEqual(self.run_phase('verify')['state'], 'verified')
        remove.assert_not_called()


if __name__ == '__main__':
    unittest.main()
