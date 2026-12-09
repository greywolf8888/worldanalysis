from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import unittest

from production_bridge import LocalProjection


class TextbookBrowseOrder(unittest.TestCase):
    def setUp(self):
        self.local = LocalProjection(SimpleNamespace())
        self.local.get = lambda: {'sync_state':'live','observed_at':'2026-12-09T14:00:00Z','data':{}}
        self.readers = {}
        for title, analysis, production in [('旧分析','2026-11-01','2020-01-01'),
                ('新分析晚制作','2026-12-09','2025-12-01'),
                ('新分析早制作','2026-12-09','2021-01-01'),('日期未知',None,None)]:
            path = Path(title + '.md')
            self.readers[path] = {'title':title,'analysis_date':{'date':analysis},
                'production_date':{'date':production},'course_completion':{'textbook':'historical_readable'}}
        self.local.textbook_index = lambda data: ({},self.readers,list(self.readers),[],(),True,None,True)
        topic = patch('production_bridge.textbook_topic', return_value='')
        topic.start()
        self.addCleanup(topic.stop)

    def test_analysis_descending_and_same_day_earliest_production(self):
        rows = self.local.textbooks(1)['items']
        self.assertEqual([x['title'] for x in rows], ['新分析早制作','新分析晚制作','旧分析','日期未知'])
        self.assertEqual(self.local.textbooks(1,order='production')['items'][0]['title'],'旧分析')
        self.assertEqual([x['title'] for x in self.local.textbooks(1,order='name')['items']],sorted(x['title'] for x in rows))

    def test_filter_and_page_size_apply_before_authoritative_page_clamp(self):
        for index in range(65):
            self.readers[Path(f'课{index:02}.md')] = {'title':f'课{index:02}',
                'course_completion':{'textbook':'historical_readable'}}
        page = self.local.textbooks(999,q='课',page_size=32,order='name')
        self.assertEqual((page['count'],page['page'],page['page_size'],len(page['items'])),(65,3,32,1))
        filtered = self.local.textbooks(3,q='课00',page_size=32)
        self.assertEqual((filtered['count'],filtered['page'],len(filtered['items'])),(1,1,1))
        with self.assertRaises(ValueError): self.local.textbooks(1,page_size=999)


if __name__ == '__main__': unittest.main()
