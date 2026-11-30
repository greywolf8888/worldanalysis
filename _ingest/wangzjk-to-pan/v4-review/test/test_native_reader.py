from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import native_reader
from production_bridge import LocalProjection


class NativeReader(unittest.TestCase):
    def setUp(self):
        self.scratch = TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(self.scratch.cleanup)
        self.workspace = Path(self.scratch.name).resolve()
        self.vault = self.workspace / '正式教材'
        self.vault.mkdir()
        self.book = self.vault / '复验教材.md'
        self.book.write_text('教材正文', encoding='utf-8')
        self.href = native_reader.obsidian_href(self.book)
        body_sha = sha256(self.book.read_bytes()).hexdigest()
        self.project = {
            'local_project_id': 'fixture',
            'analysis': {'state': 'completed', 'scope_status': '完整验收'},
            'acceptance': {'state': 'scope_accepted', 'scope_status': '完整验收'},
            'textbook': {
                'entry': str(self.book), 'state': 'registered_edition_matches', 'relation': 'own',
                'current_sha256': body_sha, 'registered_sha256': body_sha,
            },
        }
        observation = {'sync_state': 'live', 'data': {'projects': [self.project]}}
        self.local = LocalProjection(SimpleNamespace(by_id={}))
        self.local.get = Mock(return_value=observation)
        self.local.roots = Mock(return_value=[self.vault])
        self.local.historical_items = Mock(return_value={})
        roots = patch('production_bridge.reader_roots', return_value=(self.vault,))
        roots.start()
        self.addCleanup(roots.stop)

    def test_catalog_open_requires_current_registered_exact_file(self):
        self.assertEqual(self.book, self.local.textbook_reader(self.workspace, self.href))
        arbitrary_md = self.vault / '未登记教材.md'
        arbitrary_md.write_text('未登记', encoding='utf-8')
        for href in (native_reader.obsidian_href(arbitrary_md), self.href + '&file=foo', str(self.book),
                     self.href.replace('%2F', '%2f'), 'obsidian://open?path=%FF'):
            with self.subTest(href=href), self.assertRaisesRegex(ValueError, '教材尚未核实'):
                self.local.textbook_reader(self.workspace, href)
        self.book.write_text('已改动教材', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '教材尚未核实'):
            self.local.textbook_reader(self.workspace, self.href)

    def test_batch_open_does_not_allow_a_non_delivered_rank(self):
        self.local.batch_items = Mock(return_value=[
            {'item_rank': 1, 'phase': 'analysis', 'reader_href': self.href},
            {'item_rank': 2, 'phase': 'delivered', 'reader_href': self.href},
        ])
        self.assertEqual(self.book, self.local.batch_reader(self.workspace, {}, 2))
        for rank in (1, 3):
            with self.subTest(rank=rank), self.assertRaisesRegex(ValueError, '教材尚未核实'):
                self.local.batch_reader(self.workspace, {}, rank)

    def test_desktop_launch_result_distinguishes_shell_failure(self):
        shell = Mock()
        with (patch.object(native_reader, 'registered_obsidian') as registered,
              patch.object(native_reader, 'os', SimpleNamespace(name='nt', startfile=shell)),
              patch.object(native_reader, 'wait_for_obsidian_title', return_value=True) as wait):
            self.assertEqual('window_seen', native_reader.open_obsidian(self.book))
            registered.assert_called_once_with()
            shell.assert_called_once_with(self.href)
            wait.assert_called_once_with(self.book.stem, registered.return_value)
            wait.return_value = False
            self.assertEqual('requested', native_reader.open_obsidian(self.book))
            shell.side_effect = OSError('operating system failure')
            with self.assertRaisesRegex(native_reader.ReaderLaunchError, 'Windows 未能启动 Obsidian'):
                native_reader.open_obsidian(self.book)
