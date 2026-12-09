"""Real Windows handle/link operations on tiny disposable protocol fixtures."""
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '_tools/course_production'))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '_ingest/wangzjk-to-pan/v4-review'))
import cleanup_projection
import reader_media_sharing as sharing
from project import put, read, sha
from storage_inventory import open_facts


@unittest.skipUnless(os.name == 'nt', 'Windows exact-handle operation')
class ReaderMediaSharingTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.package = self.root / '整理结果/课程'
        self.entry = self.root / '阅读库/课程/课件/课程.md'
        self.canonical = self.package / '原始资料/a.mp4'
        self.reader = self.entry.parent.parent / '原始资料/a.mp4'
        self.batch = self.root / '整理结果/批次.json'
        for path in (self.canonical, self.reader, self.entry):
            path.parent.mkdir(parents=True, exist_ok=True)
        (self.entry.parents[2] / '.obsidian').mkdir()
        self.data = os.urandom(16384)
        self.canonical.write_bytes(self.data)
        self.reader.write_bytes(self.data)
        self.entry.write_text('# 课程\n[原片](../原始资料/a.mp4)\n', encoding='utf-8')
        # Existing aliases are legitimate; this operation adds exactly one.
        os.link(self.canonical, self.root / 'existing-snapshot.mp4')
        digest = sha(self.canonical)
        intake = self.package / '.course/ledger/intake.json'
        put(intake, {'sources': [{'file': 'a.mp4', 'sha256': digest}]})
        body = sha(self.entry)
        b = {'batch': str(self.batch), 'sequence': 1, 'project_id': 'project',
             'package': str(self.package), 'entry': str(self.entry), 'vault': str(self.entry.parents[2]),
             'origin': str(self.root / 'download/removed-course'), 'source_sha256': 'source',
             'parent_body_sha256': body, 'current_body_sha256': body, 'intake_sha256': sha(intake)}
        put(self.batch, {'projects': [{'sequence': 1, 'id': 'project', 'status': '已验收',
            'package': str(self.package), 'source_sha256': 'source',
            'publication': {'entry': str(self.entry), 'sha256': body}}]})
        scope = {'method': 'staged_verified_project_folder', 'basis': b,
                 'retained_root': str(self.canonical.parent), 'retained': [{'name': 'a.mp4',
                    'sha256': digest, **open_facts(self.canonical)}],
                 'reader_assets': {'原始资料/a.mp4': digest}}
        scope['scope_sha256'] = sharing.digest_json(scope)
        self.mother = self.root / f"_exchange/codex/cleanup/project-folders/{scope['scope_sha256']}/receipt.json"
        put(self.mother, {'state': 'verified', 'scope': scope})
        self.scope = sharing.plan(self.root, {'mother_receipt': str(self.mother)})
        self.review = self.root / '_qa/review.json'
        self.write_review(self.scope)

    def write_review(self, scope):
        put(self.review, {'decision': '通过', 'kind': 'exact_reader_video_allocation_review',
            'reviewer': {'role': '测试agent', 'thread_id': 'independent', 'reviewed_at': '2026-12-09T22:00:00+08:00'},
            'approved_scope_sha256': [scope['scope_sha256']]})

    def operate(self, action, scope=None):
        with patch.object(sharing, 'configured_reviewer', return_value='independent'):
            return sharing.operate(self.root, scope or self.scope, action, review=self.review,
                authorization_reference='disposable fixture authorization', executable=Path('fixture-only'))

    def test_stage_and_restore_keep_exact_paths_and_the_preexisting_alias(self):
        first = self.operate('stage')
        self.assertEqual(first['state'], 'staged')
        self.assertEqual(self.reader.stat().st_ino, self.canonical.stat().st_ino)
        self.assertEqual(self.canonical.stat().st_nlink, 3)
        self.assertEqual(self.reader.read_bytes(), self.data)
        self.operate('restore')
        self.assertNotEqual(self.reader.stat().st_ino, self.canonical.stat().st_ino)
        self.assertEqual(self.canonical.stat().st_nlink, 2)
        self.assertEqual(self.reader.read_bytes(), self.data)

    def test_hash_mismatch_cannot_replace_a_reader_file(self):
        self.reader.write_bytes(b'x' * len(self.data))
        os.utime(self.reader, ns=(self.reader.stat().st_atime_ns,
                                 self.scope['pairs'][0]['candidate']['mtime_ns']))
        with self.assertRaises(ValueError):
            self.operate('stage')
        self.assertNotEqual(self.reader.stat().st_ino, self.canonical.stat().st_ino)

    def test_link_failure_restores_the_original_without_copying_it(self):
        old = self.reader.stat().st_ino
        with patch.object(sharing.os, 'link', side_effect=OSError('fixture link failure')):
            with self.assertRaises(OSError):
                self.operate('stage')
        self.assertEqual(self.reader.stat().st_ino, old)
        self.assertEqual(self.reader.read_bytes(), self.data)
        self.assertEqual(self.canonical.stat().st_nlink, 2)

    def test_finalize_preserves_alias_and_is_idempotent_only_after_verified_release(self):
        self.operate('stage')
        with patch.object(sharing, 'readback', return_value={'fixture_reader_only': True}):
            result = self.operate('finalize')
        self.assertEqual(result['state'], 'verified')
        self.assertEqual(result['removed'], [0])
        self.assertEqual(self.reader.read_bytes(), self.data)
        self.assertEqual(self.reader.stat().st_ino, self.canonical.stat().st_ino)
        self.assertEqual(self.operate('finalize'), result)

    def test_unreviewed_code_or_range_is_rejected_before_mutation(self):
        changed = deepcopy(self.scope)
        changed['executor_sha256'] = '0' * 64
        changed['scope_sha256'] = sharing.digest_json({k: v for k, v in changed.items() if k != 'scope_sha256'})
        self.write_review(changed)
        with self.assertRaisesRegex(ValueError, '执行代码'):
            self.operate('stage', changed)
        changed = deepcopy(self.scope)
        changed['pairs'][0]['candidate']['path'] = str(self.root / 'unrelated.mp4')
        changed['scope_sha256'] = sharing.digest_json({k: v for k, v in changed.items() if k != 'scope_sha256'})
        self.write_review(changed)
        with self.assertRaisesRegex(ValueError, '超出原签收范围'):
            self.operate('stage', changed)

    def test_projection_accepts_only_the_verified_successor_and_current_alias(self):
        self.operate('stage')

        def fixture_readback(workspace, scope, directory, name, executable):
            output = directory / name
            put(output, {'checks': [{'file': '课程/课件/课程.md', 'document_sha256': sha(self.entry),
                'mode': 'preview', 'reopened': True, 'reachedBottom': True, 'missingRawLinks': []}]})
            return sharing.reference(output)

        with patch.object(sharing, 'readback', side_effect=fixture_readback):
            self.operate('finalize')
        put(self.root / '整理结果/生产控制/上线状态.json', {'test_thread': 'independent'})
        old = read(self.mother)['scope']
        members = cleanup_projection.shared_video_members(self.root, old, self.entry)
        self.assertEqual(set(members), {'a.mp4'})
        self.assertEqual(members['a.mp4']['hardlinks'], 3)
        self.reader.unlink()
        self.reader.write_bytes(self.data)
        with self.assertRaises(ValueError):
            cleanup_projection.shared_video_members(self.root, old, self.entry)

    def test_uncertain_release_is_not_resubmitted(self):
        self.operate('stage')
        receipt = self.root / sharing.RECEIPTS / self.scope['mother_scope_sha256'] / 'receipt.json'
        state = read(receipt)
        state['pending'] = 0
        put(receipt, state)
        with self.assertRaisesRegex(ValueError, '结果未知'):
            self.operate('finalize')
        self.assertTrue((receipt.parent / '0.mp4').is_file())


if __name__ == '__main__':
    unittest.main()
