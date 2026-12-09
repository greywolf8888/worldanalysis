"""The full rendered path must cover each published nested figure."""
import copy
import importlib
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / '_tools/course_production'))
import vault_delivery
from project import put


class ReaderImagePathTests(unittest.TestCase):
    def setUp(self):
        area = ROOT.parent.parent if ROOT.parent.name == '.runtime' else ROOT
        temporary = TemporaryDirectory(dir=area / '_temp', prefix='nested-reader-test-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.entry = self.root / '课/课件/课.md'
        self.state = {'sha256': 'a' * 64, 'entry': str(self.entry), 'installed_at': '2026-12-09T00:00:00Z'}
        self.publication = {'outputs': {'课件/原图/课堂配图/图.png': 'b' * 64}}
        self.view = {'file': '课/课件/课.md', 'document_sha256': 'a' * 64, 'mode': 'preview',
                     'reopened': True, 'reachedBottom': True, 'horizontalOverflow': False,
                     'visibleCitations': [], 'closedAppendices': ['原课与配套资料'], 'sections': ['步骤'],
                     'images': [{'name': '图.png', 'path': '课件/原图/课堂配图/图.png'}]}

    def observe(self, view=None, publication=None):
        path = self.root / 'render.json'
        put(path, {'checks': [view or self.view]})
        with patch.object(vault_delivery, 'verify_installed', return_value=self.entry), \
                patch.object(vault_delivery, 'reading_body', return_value='# 课\n\n## 步骤\n'):
            return vault_delivery.automated_observation(SimpleNamespace(), publication or self.publication,
                                                        self.state, path)

    def test_nested_actual_path_and_legacy_flat_receipt(self):
        self.assertEqual(self.observe()['image_seen'], '课件/原图/课堂配图/图.png')
        old = copy.deepcopy(self.view)
        old['images'] = [{'name': '图.png'}]
        self.assertEqual(self.observe(old, {'outputs': {'课件/原图/图.png': 'b' * 64}})['image_seen'], '课件/原图/图.png')

    def test_old_basename_or_a_wrong_directory_does_not_cover_nested_figure(self):
        for images in [[{'name': '图.png'}], [{'name': '图.png', 'path': '课件/原图/图.png'}],
                       [{'name': '图.png', 'path': None}],
                       [{'name': '图.png', 'path': '课件/原图/../图.png'}]]:
            view = copy.deepcopy(self.view)
            view['images'] = images
            with self.assertRaises(ValueError):
                self.observe(view)

    def test_one_basename_cannot_cover_two_distinct_published_paths(self):
        publication = copy.deepcopy(self.publication)
        publication['outputs']['课件/原图/另一处/图.png'] = 'c' * 64
        with self.assertRaises(ValueError):
            self.observe(publication=publication)
        view = copy.deepcopy(self.view)
        view['images'].append({'name': '图.png', 'path': '课件/原图/另一处/图.png'})
        self.observe(view, publication)
        view['reopened'] = False
        with self.assertRaises(ValueError):
            self.observe(view, publication)


if __name__ == '__main__':
    unittest.main()
