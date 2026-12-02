"""A failed observation cannot turn a known textbook page into an empty library."""

from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import quote

from production_bridge import LocalProjection


class TextbookCache(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.workspace = Path(self.temp.name).resolve()
        self.base = patch('production_bridge.BASE', self.workspace)
        self.base.start()
        self.addCleanup(self.base.stop)
        self.vault = self.workspace / '分析结果'
        self.overview = self.vault / '00 入口/00 项目总览.md'
        self.overview.parent.mkdir(parents=True)
        self.data = self.snapshot(['课程甲'])
        self.box = LocalProjection(SimpleNamespace(), load=lambda: self.data)
        self.box.history_at = monotonic()

    def snapshot(self, titles, observed_at='2026-12-01T11:00:00+08:00'):
        rows, links = [], []
        for index, title in enumerate(titles):
            entry = self.vault / title / '课件' / (title + '.md')
            entry.parent.mkdir(parents=True, exist_ok=True)
            entry.write_text('# ' + title, encoding='utf-8')
            digest = sha256(entry.read_bytes()).hexdigest()
            rows.append({'local_project_id': f'course-{index}', 'title': title, 'textbook': {
                'entry': str(entry), 'state': 'registered_edition_matches', 'relation': 'same_source_reuse',
                'current_sha256': digest, 'registered_sha256': digest,
            }, 'acceptance': {'state': 'same_source_reuse'}})
            links.append(f'- [{title}](../{quote(entry.relative_to(self.vault).as_posix())}) · 分析 待核实')
        self.overview.write_text('<!-- Worldanalysis:course-catalog -->\n## 按分析日期（新到旧）\n'
                                 + '\n'.join(links) + '\n<!-- /Worldanalysis:course-catalog -->\n', encoding='utf-8')
        return {'projection_status': 'available', 'observed_at': observed_at,
                'categories': [{'vault': str(self.vault)}], 'projects': rows}

    def fail_refresh(self):
        def unavailable():
            raise ValueError('projection unavailable')
        self.box.load = unavailable
        self.box.loaded_at = -float('inf')

    def test_failure_preserves_last_page_as_dated_display_only_and_blocks_reader(self):
        page = self.box.textbooks(1)
        self.assertEqual(page['count'], 1)
        self.assertIn('obsidian_href', page['items'][0])
        self.fail_refresh()
        stale = self.box.textbooks(1)
        self.assertEqual(stale['count'], 1)
        self.assertEqual([item['title'] for item in stale['items']], ['课程甲'])
        self.assertEqual(stale['observed_at'], self.data['observed_at'])
        self.assertEqual(stale['sync_state'], 'pending_sync')
        self.assertTrue(stale['display_only'])
        for item in stale['items'] + stale['overviews']:
            self.assertTrue(item['display_only'])
            self.assertNotIn('obsidian_href', item)
            self.assertNotIn('project_id', item)
        with self.assertRaises(ValueError):
            self.box.reader_data()
        with self.assertRaises(ValueError):
            self.box.textbook_reader(self.workspace, page['items'][0]['obsidian_href'])

    def test_first_failed_observation_is_unknown_not_an_empty_library(self):
        self.fail_refresh()
        page = self.box.textbooks(1)
        self.assertIsNone(page['count'])
        self.assertIsNone(page['observed_at'])
        self.assertFalse(page['display_only'])
        self.assertEqual(page['items'], [])
        self.assertEqual(page['sync_state'], 'pending_sync')

    def test_recovery_replaces_cached_content_and_restores_verified_reader_links(self):
        self.box.textbooks(1)
        self.fail_refresh()
        self.box.textbooks(1)
        self.data = self.snapshot(['课程乙', '课程丙'], '2026-12-01T12:00:00+08:00')
        self.box.load = lambda: self.data
        self.box.loaded_at = -float('inf')
        page = self.box.textbooks(1)
        self.assertEqual(page['count'], 2)
        self.assertEqual([item['title'] for item in page['items']], ['课程乙', '课程丙'])
        self.assertFalse(page['display_only'])
        self.assertEqual(page['observed_at'], self.data['observed_at'])
        self.assertTrue(all(item.get('obsidian_href') for item in page['items']))

    def test_stale_pages_are_not_mixed_across_observations(self):
        self.data = self.snapshot([f'课程{i:02}' for i in range(17)])
        self.box.textbooks(1)
        self.box.textbooks(2)
        self.data = self.snapshot(['课程新'], '2026-12-01T12:00:00+08:00')
        self.box.loaded_at = -float('inf')
        self.box.textbooks(1)
        self.fail_refresh()
        self.assertEqual(self.box.textbooks(1)['count'], 1)
        self.assertIsNone(self.box.textbooks(2)['count'])
        self.assertEqual(self.box.textbooks(2)['items'], [])

    def test_cache_is_detached_from_responses_and_never_revalidates_failed_data(self):
        page = self.box.textbooks(1)
        page['items'][0]['title'] = 'response changed elsewhere'
        self.fail_refresh()
        with patch.object(self.box, 'textbook_index', side_effect=AssertionError('must use rendered last-good page')):
            stale = self.box.textbooks(1)
        self.assertEqual(stale['items'][0]['title'], '课程甲')

    def historical_record(self, title):
        entry = self.vault / '商业经营与副业' / title / '课件' / (title + '.md')
        entry.parent.mkdir(parents=True)
        entry.write_text('# ' + title, encoding='utf-8')
        return {
            'id': 'historical-1', 'title': title, 'category': '来源入库分类',
            'entry': entry.relative_to(self.workspace).as_posix(),
            'edition_sha256': sha256(entry.read_bytes()).hexdigest(),
            'status': 'historical_same_edition_readback',
            'historical_readback_date': '2026-12-01',
            'historical_readback_timestamp': '2026-12-01T12:30:00+08:00',
        }

    def test_history_failure_preserves_only_last_verified_display_and_recovers(self):
        historical = self.historical_record('旧课程乙')
        self.box.history_at = -float('inf')
        with patch('production_bridge.historical_textbooks', side_effect=[[historical], None, [historical], []]):
            live = self.box.textbooks(1)
            self.assertEqual(live['history_sync_state'], 'live')
            active = next(item for item in live['items'] if item['title'] == historical['title'])
            self.assertTrue(active['obsidian_href'])
            self.assertEqual(active['topic'], 'biz_business')
            self.assertTrue(live['history_observed_at'])

            self.box.history_at = -float('inf')
            failed = self.box.textbooks(1)
            self.assertEqual(failed['sync_state'], 'partial')
            self.assertEqual(failed['history_sync_state'], 'pending_sync')
            self.assertEqual(failed['history_observed_at'], live['history_observed_at'])
            self.assertEqual(failed['count'], 2)
            stale = next(item for item in failed['items'] if item['title'] == historical['title'])
            self.assertTrue(stale['display_only'])
            self.assertNotIn('obsidian_href', stale)
            self.assertNotIn('project_id', stale)
            current = next(item for item in failed['items'] if item['title'] == '课程甲')
            self.assertTrue(current['obsidian_href'])
            with self.assertRaises(ValueError):
                self.box.textbook_reader(self.workspace, active['obsidian_href'])

            self.box.history_at = -float('inf')
            recovered = self.box.textbooks(1)
            self.assertEqual(recovered['history_sync_state'], 'live')
            current_history = next(item for item in recovered['items'] if item['title'] == historical['title'])
            self.assertEqual(current_history['obsidian_href'], active['obsidian_href'])

            self.box.history_at = -float('inf')
            empty = self.box.textbooks(1)
            self.assertEqual(empty['sync_state'], 'live')
            self.assertEqual(empty['count'], 1)

    def test_first_history_failure_discloses_unknown_total_but_keeps_current_results(self):
        self.box.history_at = -float('inf')
        with patch('production_bridge.historical_textbooks', return_value=None):
            page = self.box.textbooks(1)
        self.assertEqual(page['sync_state'], 'partial')
        self.assertIsNone(page['count'])
        self.assertEqual(page['visible_count'], 1)
        self.assertIsNone(page['history_observed_at'])
        self.assertTrue(page['items'][0]['obsidian_href'])

    def test_textbook_filters_use_visible_course_topic_and_do_not_reuse_another_query_cache(self):
        historical = self.historical_record('旧课程乙')
        self.box.history_at = -float('inf')
        with patch('production_bridge.historical_textbooks', return_value=[historical]):
            page = self.box.textbooks(1, q='乙', scope='historical_readable', topic='biz_business')
        self.assertEqual(page['count'], 1)
        self.assertEqual(page['visible_count'], 1)
        self.assertEqual(page['topics'], [{'value': 'biz_business', 'label': '商业经营与副业'}])
        self.assertEqual([row['title'] for row in page['items']], ['旧课程乙'])
        self.fail_refresh()
        stale = self.box.textbooks(1, q='乙', scope='historical_readable', topic='biz_business')
        unrelated = self.box.textbooks(1, q='甲')
        self.assertTrue(stale['items'][0]['display_only'])
        self.assertEqual(stale['items'][0]['topic'], 'biz_business')
        self.assertEqual(unrelated['items'], [])
        self.assertIsNone(unrelated['count'])


if __name__ == '__main__':
    unittest.main()
